"""The bulk operations: reindex, convert and drift repair.

The reindex view was the only registered view in the package and it could not
work — it handed Plone objects to a connector that expects extracted dicts,
re-sent the whole buffer after every single object, and was readable by anyone.
"""

from collections import Counter
from contextlib import ExitStack, contextmanager
from sys import getrefcount
from unittest import mock

from AccessControl import Unauthorized
from plone import api
from plone.app.testing import TEST_USER_NAME
from plone.app.testing import login
from plone.app.testing import logout
from plone.registry.interfaces import IRegistry
from zope.component import getUtility
from zope.interface import alsoProvides

from Products.ZCatalog.Catalog import Catalog

from plone.typesense import maintenance, queueprocessor, read_permissions
from plone.typesense import manager as manager_module
from plone.typesense.interfaces import IPloneTypesenseLayer, ITypesenseManager
from plone.typesense.replacement import replace_indexes
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase


PREFIX = "plone.typesense.typesense_controlpanel"


class MaintenanceBase(TypesenseEndToEndBase):

    def setUp(self):
        super().setUp()
        alsoProvides(self.request, IPloneTypesenseLayer)

    def make_content(self, count=3):
        for i in range(count):
            api.content.create(
                container=self.portal,
                type="Document",
                id=f"item-{i}",
                title=f"Item {i}",
            )
        self.flush()

    def post(self, name):
        """Traverse and call a maintenance view as a POST with a CSRF token."""
        self.request.environ["REQUEST_METHOD"] = "POST"
        token = self.portal.restrictedTraverse("@@authenticator").token()
        self.request.form["_authenticator"] = token
        view = self.portal.restrictedTraverse(f"@@{name}")
        view()
        return view


class TestReindexView(MaintenanceBase):

    def test_get_renders_the_form_without_doing_anything(self):
        self.make_content()
        self.server.reset()

        view = self.portal.restrictedTraverse("@@typesense-reindex-collection")
        self.request.environ["REQUEST_METHOD"] = "GET"
        view()

        self.assertIsNone(view.results)
        self.assertEqual(
            [],
            [
                path
                for method, path, _b, _q in self.server.requests
                if method == "POST"
            ],
            "A GET on the reindex view already wrote to Typesense.",
        )

    def test_post_reindexes_every_catalogued_object(self):
        self.make_content(count=3)
        self.server.reset()

        view = self.post("typesense-reindex-collection")

        self.assertIsNone(view.error, view.error)
        self.assertGreaterEqual(view.results["indexed"], 4)  # 3 items + portal
        titles = [d.get("Title") for d in self.server.all_documents()]
        for i in range(3):
            self.assertIn(f"Item {i}", titles)

    def test_post_sends_extracted_documents_not_plone_objects(self):
        """It used to hand content objects to json.dumps()."""
        self.make_content(count=2)
        self.server.reset()

        self.post("typesense-reindex-collection")

        for doc in self.server.all_documents():
            self.assertIn("path", doc)
            self.assertIn("SearchableText", doc)

    def test_a_batch_is_not_resent_after_every_object(self):
        """The flush used to sit inside the per-object callback."""
        self.make_content(count=5)
        self.server.reset()

        self.post("typesense-reindex-collection")

        writes = [
            path
            for method, path, _b, _q in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]
        self.assertEqual(
            1,
            len(writes),
            f"The reindex buffer was flushed {len(writes)} times for one batch.",
        )

    def test_a_post_without_a_csrf_token_is_refused(self):
        self.request.environ["REQUEST_METHOD"] = "POST"
        self.request.form.pop("_authenticator", None)
        view = self.portal.restrictedTraverse("@@typesense-reindex-collection")
        with self.assertRaises(Unauthorized):
            view()

    def test_an_anonymous_visitor_cannot_reach_it(self):
        logout()
        try:
            with self.assertRaises(Unauthorized):
                self.portal.restrictedTraverse("@@typesense-reindex-collection")()
        finally:
            login(self.portal, TEST_USER_NAME)


class TestConvertView(MaintenanceBase):

    def test_convert_clears_the_collection_first(self):
        self.make_content(count=2)
        self.flush()
        # A document Plone no longer knows about.
        collection = self.connector.current_collection
        self.server.documents[collection]["stale-uid"] = {
            "id": "stale-uid",
            "Title": "Stale",
        }

        view = self.post("typesense-convert")

        self.assertIsNone(view.error, view.error)
        self.assertTrue(view.results["cleared"])
        self.assertIsNone(
            self.server.document_by_id("stale-uid"),
            "Convert left a document behind that the catalog does not have.",
        )

    def test_searches_use_the_old_collection_until_the_new_one_is_filled(self):
        self.make_content(count=2)
        old = self.connector.current_collection
        used = []

        def index_documents(*args):
            used.append(self.connector.current_collection)
            return original(*args)

        original = maintenance.index_documents
        new = self.connector._get_next_aliased_collection_name(old)
        with mock.patch.object(maintenance, "index_documents", index_documents):
            self.post("typesense-convert")

        # The second call looks for changes others have made during the rebuild.
        self.assertEqual([old, new], used)
        self.assertEqual([self.connector.current_collection], list(self.server.documents))

    def test_a_failed_rebuild_keeps_the_old_collection(self):
        self.make_content(count=2)
        old = self.connector.current_collection
        api.portal.set_registry_record(f"{PREFIX}.index_batch_size", 1)
        results = [[], RuntimeError("no memory left")]
        with mock.patch.object(self.connector, "index", side_effect=results):
            view = self.post("typesense-convert")
        self.assertNotIn("no memory left", view.error)
        self.assertEqual(old, self.connector.current_collection)
        self.assertTrue(self.server.documents[old])

        self.post("typesense-convert")
        self.assertEqual([self.connector.current_collection], list(self.server.documents))

    def test_convert_refills_the_collection(self):
        self.make_content(count=2)
        view = self.post("typesense-convert")
        titles = [d.get("Title") for d in self.server.all_documents()]
        self.assertIn("Item 0", titles)
        self.assertGreaterEqual(view.results["indexed"], 3)


class TestSyncView(MaintenanceBase):

    def test_sync_indexes_what_typesense_is_missing(self):
        self.make_content(count=2)
        self.flush()
        collection = self.connector.current_collection
        # Lose one document behind Plone's back.
        lost = next(
            doc_id
            for doc_id, doc in self.server.documents[collection].items()
            if doc.get("Title") == "Item 0"
        )
        del self.server.documents[collection][lost]

        view = self.post("typesense-sync")

        self.assertIsNone(view.error, view.error)
        self.assertEqual(1, view.results["missing"])
        self.assertEqual(1, view.results["indexed"])
        self.assertIsNotNone(self.server.document_by_id(lost))

    def test_sync_deletes_orphans(self):
        self.make_content(count=1)
        self.flush()
        collection = self.connector.current_collection
        self.server.documents[collection]["orphan-uid"] = {
            "id": "orphan-uid",
            "Title": "Orphan",
        }

        view = self.post("typesense-sync")

        self.assertEqual(1, view.results["orphans"])
        self.assertEqual(1, view.results["deleted"])
        self.assertIsNone(self.server.document_by_id("orphan-uid"))

    def test_sync_reports_both_sides(self):
        self.make_content(count=2)
        view = self.post("typesense-sync")
        self.assertEqual(
            view.results["catalog_count"], view.results["typesense_count"]
        )

    def test_a_clean_site_needs_no_work(self):
        self.make_content(count=2)
        view = self.post("typesense-sync")
        self.assertEqual(0, view.results["missing"])
        self.assertEqual(0, view.results["orphans"])


class TestMaintenanceModule(MaintenanceBase):
    """The functions the views and the REST services share."""

    def test_catalog_documents_finds_the_content(self):
        self.make_content(count=3)
        self.assertGreaterEqual(len(dict(maintenance.catalog_documents())), 4)

    def test_typesense_uids_matches_what_was_indexed(self):
        self.make_content(count=3)
        self.assertEqual(
            {d["id"] for d in self.server.all_documents()},
            maintenance.typesense_uids(self.connector),
        )

    def test_a_disabled_integration_reports_an_error_rather_than_running(self):
        api.portal.set_registry_record(
            "plone.typesense.typesense_controlpanel.enabled", False
        )
        view = self.post("typesense-sync")
        self.assertIsNone(view.results)
        self.assertIn("disabled", view.error)


class TestIndexBatchSize(MaintenanceBase):
    """Indexing batches on its own setting, not on the search page size.

    The two shared ``bulk_size`` until stage 10.3.  Sharing it meant a batch
    size chosen to make a reindex fast also decided how many documents every
    search transferred, and the two want opposite things.
    """

    PREFIX = "plone.typesense.typesense_controlpanel"

    def imports(self):
        """The document count of each bulk import request, in order."""
        return [
            # The fake server has already parsed the only line of a request.
            len(body.splitlines()) if isinstance(body, str) else 1
            for method, path, body, _q in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]

    def test_the_import_batch_follows_index_batch_size(self):
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 2)
        self.make_content(count=5)
        self.server.reset()

        self.post("typesense-reindex-collection")

        batches = self.imports()
        self.assertGreater(len(batches), 1, "Everything went in one batch.")
        self.assertLessEqual(max(batches), 2)

    def test_the_search_page_size_no_longer_decides_the_import_batch(self):
        """A small search page must not chop the reindex into small writes."""
        api.portal.set_registry_record(f"{self.PREFIX}.bulk_size", 2)
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 100)
        self.make_content(count=5)
        self.server.reset()

        self.post("typesense-reindex-collection")

        self.assertEqual(
            1,
            len(self.imports()),
            "bulk_size still decided how the reindex was batched.",
        )

    def test_large_documents_are_sent_in_several_requests(self):
        """The text of many PDF files in one request would take longer than the timeout."""
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 100)
        self.make_content(count=5)
        self.server.reset()

        with mock.patch("plone.typesense.global_utilities.typesense.MAX_REQUEST_SIZE", 1):
            self.post("typesense-reindex-collection")

        documents = self.imports()
        self.assertEqual({1}, set(documents))
        self.assertEqual(len(maintenance.typesense_uids()), len(documents))

    def unset(self, name):
        """Take a record away, as a site that has not upgraded still has it."""
        registry = getUtility(IRegistry)
        del registry.records[f"{self.PREFIX}.{name}"]

    def test_a_site_without_the_new_record_keeps_its_old_batch_size(self):
        """The upgrade step may not have run yet."""
        api.portal.set_registry_record(f"{self.PREFIX}.bulk_size", 7)
        self.unset("index_batch_size")
        self.assertEqual(7, maintenance.get_index_batch_size())

    def test_the_default_applies_when_neither_is_set(self):
        self.unset("bulk_size")
        self.unset("index_batch_size")
        self.assertEqual(
            maintenance.DEFAULT_INDEX_BATCH_SIZE,
            maintenance.get_index_batch_size(),
        )

    def test_index_batch_size_wins_over_bulk_size(self):
        api.portal.set_registry_record(f"{self.PREFIX}.bulk_size", 7)
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 40)
        self.assertEqual(40, maintenance.get_index_batch_size())


class TestReindexAtScale(MaintenanceBase):
    """What a rebuild does with memory it cannot be given all at once.

    Stage 10.1.  A site with a hundred thousand objects cannot be reindexed
    here -- there is no server and no such site -- but the two things that
    decide whether such a run finishes are observable at any size: whether
    the ids are collected before anything is sent, and whether the objects
    each batch loads are given back afterwards.
    """

    PREFIX = "plone.typesense.typesense_controlpanel"

    def imports(self):
        return [
            path
            for method, path, _body, _q in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]

    def test_the_rebuild_sends_batches_while_it_is_still_walking_the_catalog(self):
        """Streaming, not collect-then-send.

        Recorded at each id: how many batches had already been sent by the
        time the catalog walk produced it.  If the walk finishes before the
        first batch goes out, every one of those numbers is zero -- which is
        what holding the whole set in memory looks like from outside.
        """
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 2)
        self.make_content(count=5)
        self.server.reset()

        original = maintenance.catalog_documents
        sent_so_far = []

        def watched(*args, **kw):
            for document in original(*args, **kw):
                sent_so_far.append(len(self.imports()))
                yield document

        with mock.patch.object(maintenance, "catalog_documents", watched):
            view = self.post("typesense-reindex-collection")

        self.assertIsNone(view.error, view.error)
        self.assertTrue(sent_so_far, "The catalog walk produced nothing.")
        self.assertTrue(
            any(count > 0 for count in sent_so_far),
            "Every id was collected before the first batch was sent.",
        )

    def test_the_rebuild_gives_the_zodb_cache_back_between_batches(self):
        """A savepoint alone does not shrink the object cache.

        There is no way to assert on memory itself in a test that is not
        flaky, so this asserts on the call that frees it, once per batch.
        """
        api.portal.set_registry_record(f"{self.PREFIX}.index_batch_size", 2)
        self.make_content(count=5)
        self.server.reset()

        with mock.patch.object(maintenance, "release_memory") as release:
            self.post("typesense-reindex-collection")

        self.assertEqual(len(self.imports()), release.call_count)

    def test_releasing_memory_deactivates_what_the_batch_loaded(self):
        """The call itself has to do something to the connection."""
        self.make_content(count=3)
        connection = api.portal.get()._p_jar
        before = connection._cache.cache_non_ghost_count

        maintenance.release_memory()

        self.assertLessEqual(
            connection._cache.cache_non_ghost_count,
            before,
            "release_memory() left the cache bigger than it found it.",
        )

    def test_the_reported_count_still_matches_the_catalog(self):
        """Streaming must not cost the total the view reports."""
        self.make_content(count=4)
        self.server.reset()

        view = self.post("typesense-reindex-collection")

        self.assertEqual(
            len(dict(maintenance.catalog_documents())), view.results["catalog_count"]
        )
        self.assertEqual(view.results["catalog_count"], view.results["indexed"])

    def test_index_documents_accepts_a_generator(self):
        """Nothing may call len() on what it is given."""
        self.make_content(count=3)
        self.server.reset()

        indexed = maintenance.index_documents(
            (pair for pair in maintenance.catalog_documents()), connector=self.connector
        )

        self.assertGreaterEqual(indexed.count, 4)


class TestWorkOfARebuild(MaintenanceBase):
    """What a rebuild repeats for each item decides how long it takes on a large site."""

    ITEMS = 6

    def setUp(self):
        super().setUp()
        api.portal.set_registry_record(f"{PREFIX}.index_batch_size", 3)
        self.make_content(count=self.ITEMS)
        self.flush()
        self.total = len(dict(maintenance.catalog_documents()))

    @contextmanager
    def count_calls(self, *names):
        """Count the calls of functions, wherever a module has imported them."""
        calls = Counter()
        with ExitStack() as patches:
            for name in names:
                original = getattr(read_permissions, name)

                def count(*args, name=name, original=original):
                    calls[name] += 1
                    return original(*args)

                for module in (read_permissions, queueprocessor, maintenance):
                    if getattr(module, name, None) is original:
                        patches.enter_context(mock.patch.object(module, name, count))
            yield calls

    def test_the_schemata_are_read_once_per_batch(self):
        batches = -(-self.total // 3)
        documents = [*maintenance.catalog_documents()]
        with self.count_calls("get_private_fields", "is_viewable") as calls:
            maintenance.index_documents(documents, self.connector)
        self.assertEqual({"get_private_fields": batches, "is_viewable": self.total}, dict(calls))

    def test_a_single_change_looks_at_the_permission_once(self):
        with self.count_calls("is_viewable") as calls:
            self.portal["item-0"].reindexObject()
            self.flush()
        self.assertEqual({"is_viewable": 1}, dict(calls))

    def test_a_field_that_becomes_private_between_two_batches(self):
        catalog = api.portal.get_tool("portal_catalog")
        documents = [*maintenance.catalog_documents()]
        original, private = self.connector.index, set()

        def index(*args):
            private.add("Title")
            return original(*args)

        with (
            mock.patch.object(queueprocessor, "get_restricted_names", lambda: {*private}),
            mock.patch.object(maintenance, "get_restricted_names", lambda: {*private}),
            mock.patch.object(self.connector, "index", index),
        ):
            self.connector.clear()
            maintenance.index_documents(documents, self.connector)
        titles = [bool(self.server.document_by_id(uid).get("Title")) for uid, _path in documents]
        self.assertEqual([True] * 3 + [False] * (self.total - 3), titles)
        self.assertIn("Title", catalog.indexes())

    def test_the_records_are_not_kept(self):
        """The number of records in memory must not depend on the size of the site."""
        original, records = Catalog.__getitem__, []

        def load(catalog, key):
            record = original(catalog, key)
            records.append(record)
            return record

        in_memory = []
        with mock.patch.object(Catalog, "__getitem__", load):
            for _document in maintenance.catalog_documents():
                in_memory.append(sum(getrefcount(record) > 3 for record in records))
        self.assertEqual(self.total, len(records))
        self.assertLessEqual(max(in_memory), 1)


class TestExport(MaintenanceBase):
    """Typesense separates documents with line feeds, and leaves other separators as they are."""

    TAGS = ("one\u2028two", "one\u2029two", "one\x85two", "Übung")

    def setUp(self):
        super().setUp()
        self.page = api.content.create(
            self.portal, "Document", "seite\u2028", title="Page", subject=self.TAGS
        )
        self.flush()

    def test_a_synchronization(self):
        maintenance.reindex_site()
        self.flush()
        result = maintenance.synchronize()
        self.assertEqual((0, 0, 0), tuple(result[k] for k in ("missing", "outdated", "orphans")))

    def test_the_values_of_an_index(self):
        maintenance.reindex_site()
        replace_indexes(["Subject", "getId"])
        manager = getUtility(ITypesenseManager)
        for limit in (manager_module.MAX_SEARCHES, 0):
            with self.subTest(limit), mock.patch.object(manager_module, "MAX_SEARCHES", limit or 1):
                manager_module._VALUES.clear()
                self.assertEqual({tag: 1 for tag in self.TAGS}, manager.count_values("Subject"))


class TestRememberedValues(MaintenanceBase):
    def test_their_number_is_limited(self):
        tags = [f"tag {number}" for number in range(8)]
        for number, tag in enumerate(tags):
            api.content.create(self.portal, "Document", f"page-{number}", subject=(tag, "all"))
        self.flush()
        maintenance.reindex_site()
        expected = {**dict.fromkeys(tags, 1), "all": 8}
        manager = getUtility(ITypesenseManager)
        for limit in (100, 9, 4, 0):
            with self.subTest(limit), mock.patch.object(manager_module, "MAX_VALUES", limit):
                manager_module._VALUES.clear()
                for _again in range(3):
                    self.assertEqual(expected, manager.count_values("Subject"))
                    self.assertLessEqual(len(manager_module._VALUES), limit)
                    self.assertIn("Document", manager.count_values("portal_type"))
                    self.assertLessEqual(len(manager_module._VALUES), limit)
