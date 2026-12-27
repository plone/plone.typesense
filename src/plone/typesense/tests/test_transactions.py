"""Typesense follows the transactions of Plone, whoever changes portal_catalog."""

from plone import api
from plone.app.testing import logout
from plone.app.testing import SITE_OWNER_NAME
from plone.app.testing import SITE_OWNER_PASSWORD
from plone.app.testing import TEST_USER_ID
from plone.testing.zope import Browser
from plone.typesense import maintenance
from plone.typesense.interfaces import IndexingActions
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.queueprocessor import remember_unsent
from plone.typesense.tests.test_replacement import ReplacementTestCase
from plone.uuid.interfaces import IUUID
from transaction import TransactionManager
from unittest import mock
from ZODB.POSException import ConflictError

import json
import transaction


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
            mock.patch.object(self.connector, "index", side_effect=RuntimeError),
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
            self.assertEqual(5 - len(published), len(self.ids(Title="roll", review_state="private")))
        self.assertEqual([f"roll-{number}" for number in range(5)], published)


class TestSynchronize(TransactionTestCase):
    def test_outdated_documents(self):
        for change in (
            {"modified": 60},
            {"review_state": "private"},
            {"path": "/plone/elsewhere"},
            {"allowedRolesAndUsers": ["Manager"]},
        ):
            with self.subTest(change):
                self.document(self.page).update(change)
                self.assertEqual(1, maintenance.synchronize()["outdated"])
                self.assertEqual(0, maintenance.synchronize()["outdated"])
                self.assertEqual("published", self.document(self.page)["review_state"])

    def test_documents_that_could_not_be_sent(self):
        with (
            mock.patch.object(self.connector, "index", side_effect=RuntimeError),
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
        remember_unsent(self.catalog, IndexingActions(all_paths={IUUID(self.page): {"/plone/bagel"}}))
        self.flush()
        self.assertEqual([], self.ids(Title="bagel"))
        browser = Browser(self.layer["app"])
        browser.addHeader("Accept", "application/json")
        browser.addHeader("Authorization", f"Basic {SITE_OWNER_NAME}:{SITE_OWNER_PASSWORD}")
        browser.post(f"{self.portal.absolute_url()}/@typesense-sync", "")
        self.assertEqual(1, json.loads(browser.contents)["outdated_count"])
        transaction.begin()
        self.assertEqual({}, get_unsent(self.catalog))
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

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
