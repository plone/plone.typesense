"""Typesense follows the transactions of Plone, whoever changes portal_catalog."""

import json
from collections import defaultdict
from types import SimpleNamespace
from unittest import mock

import transaction
from transaction import TransactionManager
from ZODB.POSException import ConflictError

from plone import api
from plone.app.testing import (
    SITE_OWNER_NAME,
    SITE_OWNER_PASSWORD,
    TEST_USER_ID,
    TEST_USER_NAME,
    login,
    logout,
)
from plone.testing.zope import Browser
from plone.typesense import maintenance
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.queueprocessor import IndexProcessor, get_unsent, remember_unsent
from plone.typesense.tests.test_replacement import ReplacementTestCase
from plone.uuid.interfaces import IUUID
from typesense.exceptions import TypesenseClientError
from zope.component import getUtility


class TransactionTestCase(ReplacementTestCase):
    def document(self, obj):
        return self.server.document_by_id(IUUID(obj))

    def other_catalog(self):
        """Return portal_catalog as another process sees it, and its transactions."""
        transactions = TransactionManager()
        connection = self.portal._p_jar.db().open(transactions)
        self.addCleanup(connection.close)
        self.addCleanup(transactions.abort)
        app = connection.root()["Application"]
        return app.unrestrictedTraverse(self.catalog.getPhysicalPath()), transactions

    def retract_in_another_process(self, obj):
        """Take the permissions away like ``reindexObjectSecurity``, the metadata stays the same."""
        catalog, transactions = self.other_catalog()
        path = "/".join(obj.getPhysicalPath())
        other = catalog.unrestrictedTraverse(path)
        for permission in ("View", "Access contents information"):
            other.manage_permission(permission, ["Manager"])
        record = catalog._catalog.uids[path]
        index = catalog._catalog.getIndex("allowedRolesAndUsers")
        index.index_object(record, SimpleNamespace(allowedRolesAndUsers=["Manager"]))
        transactions.commit()

    @property
    def processor(self):
        return getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")

    def fail_to_read(self, *failing):
        original = IndexProcessor.get_data
        ids = {IUUID(obj) for obj in failing}

        def get_data(processor, uuid, attributes=None, obj=None):
            if uuid in ids:
                raise RuntimeError("Broken indexer")
            return original(processor, uuid, attributes, obj)

        return mock.patch.object(IndexProcessor, "get_data", get_data)

    def reject(self, *objects, actions=("update", "upsert")):
        self.server.rejected = {(action, IUUID(obj)) for action in actions for obj in objects}

    def assert_waiting(self, *objects):
        self.assertEqual({IUUID(obj) for obj in objects}, {*get_unsent(self.catalog)})


class TestRollback(TransactionTestCase):
    def test_a_savepoint_undoes_what_a_search_has_sent(self):
        self.page.title = "Croissant"
        self.page.reindexObject()
        savepoint = transaction.savepoint()
        api.content.transition(self.toast, "publish")
        self.create("pretzel", "Pretzel")
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        savepoint.rollback()
        self.flush()
        self.assertEqual([], self.ids(Title="pretzel"))
        self.assertEqual(["bagel"], self.ids(Title="croissant"))
        self.assertEqual("private", self.document(self.toast)["review_state"])
        logout()
        self.assertEqual([], self.ids(Title="toast"))

    def test_a_savepoint_before_the_first_change(self):
        savepoint = transaction.savepoint()
        api.content.transition(self.toast, "publish")
        self.assertEqual(["toast"], self.ids(Title="toast"))
        savepoint.rollback()
        api.content.transition(self.page, "retract")
        self.flush()
        self.assertEqual("private", self.document(self.toast)["review_state"])
        self.assertEqual("private", self.document(self.page)["review_state"])

    def test_a_savepoint_undoes_what_is_only_queued(self):
        savepoint = transaction.savepoint()
        self.create("pretzel", "Pretzel")
        self.assertEqual(["pretzel"], self.ids(id="pretzel"))
        savepoint.rollback()
        self.flush()
        self.assertEqual([], self.ids(Title="pretzel"))

    def test_a_conflict_keeps_the_change_of_the_other_transaction(self):
        catalog, transactions = self.other_catalog()
        self.page.title = "Croissant"
        self.page.reindexObject()
        self.assertEqual(["bagel"], self.ids(Title="croissant"))
        page = catalog.unrestrictedTraverse(self.page.getPhysicalPath())
        page.title = "Baguette"
        transactions.commit()
        with self.assertRaises(ConflictError):
            transaction.commit()
        transaction.abort()
        self.assertEqual("Baguette", self.document(self.page)["Title"])


class TestChangesWithoutTheQueue(TransactionTestCase):
    def test_reindexing_one_index(self):
        self.page.description = "Has a hole"
        self.catalog.reindexIndex("Description", None)
        self.flush()
        self.assertEqual(["bagel"], self.ids(Description="hole"))
        self.assertEqual("Bagel with cheese", self.document(self.page)["Title"])

    def test_refreshing_the_catalog(self):
        self.page.title = "Croissant"
        self.catalog.refreshCatalog(clear=1)
        self.flush()
        self.assertEqual(["bagel"], self.ids(Title="croissant"))
        self.assertEqual(["toast"], self.ids(Title="toast"))

    def test_an_aborted_removal(self):
        self.catalog.uncatalog_object("/".join(self.page.getPhysicalPath()))
        transaction.abort()
        self.create("pretzel", "Pretzel")
        self.flush()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_removing_the_leftover_of_moved_content(self):
        leftover = "/plone/old/bagel"
        self.catalog._old_catalog_object(self.page, leftover)
        self.page.reindexObject()
        self.flush()
        self.catalog.uncatalog_object(leftover)
        self.flush()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_many_changes_do_not_wait_for_the_commit(self):
        with mock.patch("plone.typesense.queueprocessor.MAX_QUEUED", 2):
            for number in range(5):
                self.create(f"roll-{number}", "Roll")
                self.catalog.getCounter()
            sent = [doc for doc in self.server.all_documents() if doc["Title"] == "Roll"]
            self.assertGreaterEqual(len(sent), 4)
            transaction.abort()
        self.assertEqual([], [d for d in self.server.all_documents() if d["Title"] == "Roll"])

    def test_rebuilding_the_catalog(self):
        self.server.document_by_id(IUUID(self.page))["Title"] = "Wrong"
        old = self.server.resolve("content")
        self.catalog.manage_catalogRebuild()
        self.assertNotEqual(old, self.server.resolve("content"))
        self.flush()
        self.assertEqual("Bagel with cheese", self.document(self.page)["Title"])

    def test_a_failed_rebuild_of_the_catalog_keeps_the_documents(self):
        with (
            mock.patch.object(self.connector, "index", side_effect=TypesenseClientError),
            self.assertLogs("plone.typesense", "ERROR"),
        ):
            self.catalog.manage_catalogRebuild()
        self.flush()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_clearing_the_catalog(self):
        self.catalog.manage_catalogClear()
        self.assertEqual([], self.ids(Title="bagel"))
        transaction.abort()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))


class TestOpenResults(TransactionTestCase):
    def test_a_loop_reaches_all_results_while_it_changes_them(self):
        api.portal.set_registry_record("plone.typesense.typesense_controlpanel.bulk_size", 2)
        for number in range(5):
            self.create(f"roll-{number}", "Roll")
        self.flush()
        published = []
        for brain in self.catalog(Title="roll", review_state="private", sort_on="id"):
            api.content.transition(brain.getObject(), "publish")
            published.append(brain.getId)
            private = self.ids(Title="roll", review_state="private")
            self.assertEqual(5 - len(published), len(private))
        self.assertEqual([f"roll-{number}" for number in range(5)], published)


    def test_an_outage_during_the_loop_does_not_keep_the_content_from_being_saved(self):
        api.portal.set_registry_record("plone.typesense.typesense_controlpanel.bulk_size", 1)
        results = self.catalog(Title="cheese", sort_on="id")
        self.assertEqual("bagel", results[0].getId)
        self.server.stop()
        with self.assertLogs("plone.typesense", "ERROR"):
            api.content.transition(self.page, "retract")
            self.flush()
        self.assertIn(IUUID(self.page), get_unsent(self.catalog))
        self.server.start()


class TestRejectedWrites(TransactionTestCase):
    """Typesense answers, but does not store all of the documents."""

    #: One query for Typesense alone, and one that portal_catalog sorts.
    QUERIES = ({}, {"sort_on": "getObjPositionInParent"})

    def retract(self, obj):
        with self.assertLogs("plone.typesense", "ERROR"):
            api.content.transition(obj, "retract")
            self.flush()

    def assert_hidden(self, title):
        for query in self.QUERIES:
            with self.subTest(title, **query):
                self.assertEqual([], self.ids(Title=title, **query))

    def test_a_rejected_retraction_is_hidden_until_it_succeeds(self):
        self.reject(self.page)
        self.retract(self.page)
        self.assertEqual("published", self.document(self.page)["review_state"])
        self.assert_waiting(self.page)
        self.assert_hidden("bagel")
        transaction.begin()
        logout()
        self.assertEqual([], self.ids(UID=IUUID(self.page)))
        self.assert_hidden("bagel")

        self.server.rejected.clear()
        login(self.portal, TEST_USER_NAME)
        self.create("roll", "Roll")
        self.flush()
        self.assert_waiting()
        self.assertEqual("private", self.document(self.page)["review_state"])
        self.assertEqual(["bagel"], self.ids(Title="bagel"))
        logout()
        self.assert_hidden("bagel")

    def test_the_other_documents_of_a_request_are_available(self):
        self.reject(self.page)
        self.toast.title = "Croissant"
        self.toast.reindexObject(idxs=["Title"])
        self.retract(self.page)
        self.assert_waiting(self.page)
        for query in self.QUERIES:
            self.assertEqual(["toast"], self.ids(Title="croissant", **query))

    def test_a_complete_document_replaces_a_rejected_update(self):
        self.reject(self.page, actions=["update"])
        self.retract(self.page)
        self.assert_waiting()
        self.assertEqual("private", self.document(self.page)["review_state"])

    def test_a_rejected_new_document(self):
        with self.assertLogs("plone.typesense", "ERROR"):
            pretzel = self.create("pretzel", "Pretzel")
            self.reject(pretzel)
            self.flush()
        self.assert_waiting(pretzel)
        self.assertEqual(["pretzel"], self.ids(id="pretzel"))
        self.assert_hidden("pretzel")

    def test_an_answer_that_misses_a_document_confirms_none_of_them(self):
        self.server.unanswered = {IUUID(self.page)}
        self.toast.title = "Croissant"
        self.toast.reindexObject(idxs=["Title"])
        self.retract(self.page)
        self.assert_waiting(self.page, self.toast)
        self.assert_hidden("bagel")
        self.server.unanswered.clear()
        self.create("roll", "Roll")
        self.flush()
        self.assert_waiting()
        self.assertEqual("private", self.document(self.page)["review_state"])
        self.assertEqual(["toast"], self.ids(Title="croissant"))

    def test_a_search_that_discovers_the_failure(self):
        for query in self.QUERIES:
            with self.subTest(**query):
                savepoint = transaction.savepoint()
                self.reject(self.page)
                with self.assertLogs("plone.typesense", "ERROR"):
                    api.content.transition(self.page, "retract")
                    self.assertEqual([], self.ids(Title="bagel", **query))
                savepoint.rollback()
                self.server.rejected.clear()
                self.assertEqual(["bagel"], self.ids(Title="bagel", **query))

    def test_a_later_change_of_one_field_does_not_hide_the_failure(self):
        self.reject(self.page)
        self.retract(self.page)
        self.server.rejected.clear()
        with mock.patch("plone.typesense.queueprocessor.MAX_REPEATED", 0):
            self.page.title = "Croissant"
            self.page.reindexObject(idxs=["Title"])
            self.flush()
        self.assert_waiting()
        self.assertEqual("Croissant", self.document(self.page)["Title"])
        self.assertEqual("private", self.document(self.page)["review_state"])

    def test_a_document_that_always_fails_does_not_block_the_others(self):
        first, second = sorted([self.page, self.toast], key=IUUID)
        self.reject(first, second)
        with self.assertLogs("plone.typesense", "ERROR"):
            for obj in (first, second):
                obj.reindexObject()
            self.flush()
        self.reject(first)
        with mock.patch("plone.typesense.queueprocessor.MAX_REPEATED", 1):
            for number in range(40):
                self.create(f"roll-{number}", "Roll")
                self.flush()
                if len(get_unsent(self.catalog)) == 1:
                    break
        self.assert_waiting(first)

    def test_a_rejected_document_of_an_aborted_transaction(self):
        api.content.transition(self.toast, "publish")
        self.assertEqual(["toast"], self.ids(Title="toast"))
        self.reject(self.toast)
        with self.assertLogs("plone.typesense", "ERROR") as logs:
            transaction.abort()
        self.assertIn("aborted transaction", logs.output[-1])
        self.assertIn(IUUID(self.toast), logs.output[-1])


class TestUnreadableContent(TransactionTestCase):
    def test_it_is_hidden_and_does_not_keep_others_from_being_saved(self):
        with self.fail_to_read(self.page), self.assertLogs("plone.typesense", "ERROR"):
            api.content.transition(self.page, "retract")
            self.assertEqual([], self.ids(Title="bagel"))
            self.flush()
            self.create("pretzel", "Pretzel")
            self.flush()
        self.assert_waiting(self.page)
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        logout()
        self.assertEqual([], self.ids(Title="bagel"))

        login(self.portal, TEST_USER_NAME)
        self.create("roll", "Roll")
        self.flush()
        self.assertEqual({}, get_unsent(self.catalog))
        self.assertEqual("private", self.document(self.page)["review_state"])

    def test_an_earlier_document_of_the_transaction_does_not_count(self):
        self.page.reindexObject()
        self.catalog.getCounter()
        with self.fail_to_read(self.page), self.assertLogs("plone.typesense", "ERROR"):
            api.content.transition(self.page, "retract")
            self.flush()
        self.assert_waiting(self.page)

    def test_a_bug_during_a_search_does_not_lose_the_change(self):
        with (
            mock.patch.object(self.connector, "index", side_effect=RuntimeError("Bug")),
            mock.patch.object(self.connector, "update", side_effect=RuntimeError("Bug")),
            self.assertLogs("plone.typesense", "ERROR"),
        ):
            api.content.transition(self.page, "retract")
            self.assertEqual([], self.ids(Title="bagel"))
        self.flush()
        self.assertEqual("private", self.document(self.page)["review_state"])


class TestSynchronize(TransactionTestCase):
    def test_outdated_documents(self):
        for change in (
            {"modified": 60},
            {"review_state": "private"},
            {"path": "/plone/elsewhere"},
            {"allowedRolesAndUsers": ["Manager"]},
            {"expires": 60},
            {"effective": 60},
            {"catalog_version": self.document(self.page)["catalog_version"] - 1},
        ):
            with self.subTest(change):
                self.document(self.page).update(change)
                self.assertEqual(1, maintenance.synchronize()["outdated"])
                self.assertEqual(0, maintenance.synchronize()["outdated"])
                self.assertEqual("published", self.document(self.page)["review_state"])

    def test_documents_that_could_not_be_sent(self):
        with (
            mock.patch.object(self.connector, "index", side_effect=TypesenseClientError),
            self.assertLogs("plone.typesense", "ERROR"),
        ):
            self.page.title = "Croissant"
            self.page.reindexObject()
            self.flush()
        self.assertEqual([], self.ids(Title="croissant"))
        page = self.portal.restrictedTraverse("@@typesense-sync")
        self.assertIn(f"{page.unsent} documents changed while", " ".join(page().split()))
        self.assertEqual(1, maintenance.synchronize()["outdated"])
        self.assertEqual(["bagel"], self.ids(Title="croissant"))
        self.assertEqual({}, get_unsent(self.catalog))

    def test_the_rest_service_saves_that_documents_are_sent(self):
        remember_unsent(self.catalog, {IUUID(self.page): {"/plone/bagel"}})
        self.flush()
        self.assertEqual([], self.ids(Title="bagel"))
        browser = Browser(self.layer["app"])
        browser.addHeader("Accept", "application/json")
        browser.addHeader("Authorization", f"Basic {SITE_OWNER_NAME}:{SITE_OWNER_PASSWORD}")
        browser.post(f"{self.portal.absolute_url()}/@typesense-sync", "")
        answer = json.loads(browser.contents)
        self.assertEqual(("ok", 1, 0), tuple(map(answer.get, ("status", "outdated_count", "failed_count"))))
        transaction.begin()
        self.assertEqual({}, get_unsent(self.catalog))
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def retract_during_an_outage(self, *objects):
        with (
            mock.patch.object(self.connector, "_import", side_effect=TypesenseClientError),
            self.assertLogs("plone.typesense", "ERROR"),
        ):
            for obj in objects:
                api.content.transition(obj, "retract")
            self.flush()
        self.assert_waiting(*objects)

    def test_a_failed_repair_stays_hidden(self):
        api.content.transition(self.toast, "publish")
        self.flush()
        self.retract_during_an_outage(self.page, self.toast)
        repairs = {
            "rejected": (self.page, ()),
            "unreadable": (None, (self.page,)),
        }
        for name, (rejected, unreadable) in repairs.items():
            with self.subTest(name):
                self.reject(*filter(None, [rejected]))
                with self.fail_to_read(*unreadable), self.assertLogs("plone.typesense", "ERROR"):
                    result = maintenance.synchronize()
                    self.flush()
                self.assertEqual(1, result["failed"])
                self.assert_waiting(self.page)
                self.assertEqual("private", self.document(self.toast)["review_state"])
                logout()
                self.assertEqual([], self.ids(Title="cheese"))
                login(self.portal, TEST_USER_NAME)
                self.assertEqual(["toast"], self.ids(Title="cheese"))
                self.server.rejected.clear()

        self.assertEqual(0, maintenance.synchronize()["failed"])
        self.assert_waiting()
        self.assertEqual("private", self.document(self.page)["review_state"])
        self.assertEqual(["bagel", "toast"], self.ids(Title="cheese"))
        logout()
        self.assertEqual([], self.ids(Title="cheese"))

    def test_the_views_report_a_failed_repair(self):
        self.document(self.page)["review_state"] = "private"
        self.reject(self.page)
        browser = Browser(self.layer["app"])
        browser.addHeader("Accept", "application/json")
        browser.addHeader("Authorization", f"Basic {SITE_OWNER_NAME}:{SITE_OWNER_PASSWORD}")
        browser.post(f"{self.portal.absolute_url()}/@typesense-sync", "")
        answer = json.loads(browser.contents)
        self.assertEqual(("incomplete", 1), (answer["status"], answer["failed_count"]))
        transaction.begin()
        self.assert_waiting(self.page)

        for name in ("sync", "convert", "reindex-collection"):
            with self.subTest(name):
                view = self.portal.restrictedTraverse(f"@@typesense-{name}")
                view.results = defaultdict(int, failed=7)
                page = " ".join(view().split())
                self.assertIn("incomplete</strong>", page)
                self.assertIn("7 documents", page)

    def test_a_permission_that_another_process_changes_during_the_repair(self):
        self.document(self.page)["review_state"] = "private"
        original = self.connector.index

        def index(*args):
            self.retract_in_another_process(self.page)
            return original(*args)

        with mock.patch.object(self.connector, "index", index):
            result = maintenance.synchronize()
        self.assertEqual(1, result["failed"])
        self.assertIsNone(self.document(self.page))
        self.flush()
        self.assert_waiting(self.page)
        maintenance.synchronize()
        self.assertEqual(["Manager"], self.document(self.page)["allowedRolesAndUsers"])
        self.assert_waiting()

    def test_removed_content_does_not_wait_forever(self):
        remember_unsent(self.catalog, {"gone": {"/plone/gone"}})
        maintenance.synchronize()
        self.assert_waiting()

    def test_content_that_others_create_in_the_meantime(self):
        catalog, transactions = self.other_catalog()
        self.catalog.getCounter()
        path = "/plone/pretzel"
        records = catalog._catalog
        records.uids[path] = 4711
        records.paths[4711] = path
        transactions.commit()
        documents = self.server.documents[self.server.resolve("content")]
        documents["pretzel"] = {"id": "pretzel", "path": path}
        documents["orphan"] = {"id": "orphan", "path": "/plone/orphan"}
        self.assertEqual(1, maintenance.synchronize()["orphans"])
        self.assertIn("pretzel", documents)
        self.assertNotIn("orphan", documents)

    def test_a_rebuild_finds_what_others_have_changed_meanwhile(self):
        original = self.connector.use_collection

        def use_collection(name):
            # The old collection gets the permission of another transaction, the new one does not.
            documents = self.server.documents[name]
            documents[IUUID(self.page)]["allowedRolesAndUsers"] = [f"user:{TEST_USER_ID}"]
            original(name)

        with mock.patch.object(self.connector, "use_collection", use_collection):
            maintenance.rebuild()
        self.assertIn("Anonymous", self.document(self.page)["allowedRolesAndUsers"])


class TestRebuild(TransactionTestCase):
    def test_a_rejected_document_keeps_the_old_collection(self):
        old = self.server.resolve("content")
        remember_unsent(self.catalog, {IUUID(self.toast): {"/plone/toast"}})
        self.reject(self.page)
        with (
            self.assertLogs("plone.typesense", "ERROR"),
            self.assertRaisesRegex(TypesenseError, "1 documents"),
        ):
            maintenance.rebuild()
        self.assertEqual(old, self.server.resolve("content"))
        self.assertEqual(["bagel"], self.ids(Title="cheese"))
        self.assert_waiting(self.toast)

    def test_unreadable_content_is_left_out_and_reported(self):
        with self.fail_to_read(self.page), self.assertLogs("plone.typesense", "ERROR"):
            result = maintenance.rebuild()
        self.assertEqual((1, result["catalog_count"] - 1), (result["failed"], result["indexed"]))
        self.assertIsNone(self.document(self.page))
        self.assert_waiting(self.page)
        self.assertEqual(0, maintenance.rebuild()["failed"])
        self.assert_waiting()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def find_public(self, collection):
        """Return the ids of all documents that everybody may see."""
        documents = self.server.documents[collection].values()
        return {doc["id"] for doc in documents if "Anonymous" in doc["allowedRolesAndUsers"]}

    def check_retraction(self, rebuild, step):
        """Another process retracts the page after its document was sent to the new collection."""
        original = getattr(self.connector, step)
        steps = []

        def index(*args):
            result = original(*args)
            steps or self.retract_in_another_process(self.page)
            steps.append(args)
            return result

        def use_collection(name):
            self.retract_in_another_process(self.page)
            original(name)

        replacement = {"index": index, "use_collection": use_collection}[step]
        with mock.patch.object(self.connector, step, replacement):
            rebuild()
        public = self.find_public(self.server.resolve("content"))
        self.assertNotIn(IUUID(self.page), public)
        self.assertIn(IUUID(self.portal.news), public)

    def setUp(self):
        super().setUp()
        news = self.create("news", "News")
        api.content.transition(news, "publish")
        self.flush()

    def test_a_retraction_while_documents_are_sent(self):
        original, public = self.connector.use_collection, []

        def use_collection(name):
            public.append(self.find_public(name))
            original(name)

        with mock.patch.object(self.connector, "use_collection", use_collection):
            self.check_retraction(maintenance.rebuild, "index")
        self.assertNotIn(IUUID(self.page), public[0])
        self.assertEqual(["Manager"], self.document(self.page)["allowedRolesAndUsers"])
        self.assert_waiting()

    def test_a_retraction_right_before_the_new_collection_is_used(self):
        self.check_retraction(maintenance.rebuild, "use_collection")
        self.assertEqual(["Manager"], self.document(self.page)["allowedRolesAndUsers"])

    def test_a_retraction_while_an_upgrade_rebuilds(self):
        self.check_retraction(maintenance.reindex_site, "index")
        self.assert_waiting(self.page)

    def test_a_retraction_while_portal_catalog_is_rebuilt(self):
        self.check_retraction(self.catalog.clearFindAndRebuild, "index")
        self.assert_waiting(self.page)

    def test_changes_of_the_same_transaction_are_complete(self):
        self.create("pretzel", "Pretzel")
        api.content.transition(self.toast, "publish")
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        maintenance.reindex_site()
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        self.assertIn(IUUID(self.toast), self.find_public(self.server.resolve("content")))
        self.flush()
        self.assert_waiting()
