"""The end-to-end suite, re-run against a real Typesense server.

``test_end_to_end_search.py`` and ``test_schema_contract.py`` prove what Plone
sends and that it satisfies the rules Typesense *documents*.  Only a real
server proves the rules it *applies*, so this mirrors them: same behaviour,
no fake.

Run with a server up::

    ./start-typesense.sh
    TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest \\
        src/plone/typesense/tests/test_real_typesense_contract.py -v

Content is written through the ordinary path — create, then commit, which
drains the CMFCore indexing queue — so the write path is under test too, not
just the query layer.
"""

import json
import unittest

import transaction
import typesense
from DateTime import DateTime
from plone import api
from plone.app.testing import TEST_USER_ID
from plone.app.testing import TEST_USER_NAME
from plone.app.testing import login
from plone.app.testing import logout
from plone.app.testing import setRoles
from plone.app.textfield.value import RichTextValue
from plone.dexterity.fti import DexterityFTI
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from typesense.exceptions import TypesenseClientError
from unittest import mock
from plone.typesense.interfaces import ITypesenseManager
from zope.component import getUtility

from plone.typesense import maintenance
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.indexes import exact_key
from plone.typesense.mapping import MappingAdapter
from plone.typesense.read_permissions import get_private_fields
from plone.typesense.read_permissions import remember_removed_fields
from plone.typesense.scoped_search import _generate_scoped_key
from plone.typesense.scoped_search import generate_scoped_search_key
from plone.typesense.testing import PLONE_TYPESENSE_REAL_FIXTURE, PLONE_TYPESENSE_REAL_FUNCTIONAL_TESTING
from plone.typesense.testing import real_typesense_available
from plone.typesense.tests.test_read_permissions import MODEL
from plone.typesense.text import WORDS_PER_PART


def _richtext(html):
    return RichTextValue(html, "text/html", "text/x-html-safe")


@unittest.skipUnless(
    real_typesense_available(),
    "No real Typesense server. Run ./start-typesense.sh and set "
    "TYPESENSE_TEST_SERVER=1.",
)
class RealTypesenseBase(unittest.TestCase):
    """A Plone site wired to a real Typesense, with a clean collection."""

    layer = PLONE_TYPESENSE_REAL_FUNCTIONAL_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        self.request = self.layer["request"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        self.catalog = api.portal.get_tool("portal_catalog")
        self.connector = getUtility(ITypesenseConnector)
        self.connector.data.client = None
        # Every test starts from an empty collection built from the shipped
        # schema, so a failure is never inherited from the previous one.
        self.connector.clear()

    def tearDown(self):
        transaction.abort()
        self.connector.data.client = None

    # -- helpers ------------------------------------------------------

    def make(self, id_, title, body=None, **kw):
        if body is not None:
            kw["text"] = _richtext(f"<p>{body}</p>")
        return api.content.create(
            container=self.portal, type="Document", id=id_, title=title, **kw
        )

    def flush(self):
        """Commit, which drains the indexing queue into Typesense."""
        transaction.commit()

    def client(self):
        return self.connector.get_client()

    def collection(self):
        return self.client().collections[self.connector.current_collection]

    def raw_search(self, **params):
        params.setdefault("query_by", "SearchableText")
        return self.collection().documents.search(params)

    def titles(self, results):
        return sorted(brain.Title for brain in results)


class TestTheShippedSchemaIsAccepted(RealTypesenseBase):
    """Question 6.1: would a real server create this collection at all?"""

    def test_the_collection_exists_after_clear(self):
        schema = self.collection().retrieve()
        self.assertTrue(schema.get("fields"))

    def test_every_declared_field_survived(self):
        from plone.typesense.controlpanels.typesense_controlpanel.controlpanel import (
            ITypesenseControlpanel,
        )

        declared = {
            f["name"] for f in ITypesenseControlpanel["ts_schema"].default["fields"]
        }
        actual = {f["name"] for f in self.collection().retrieve()["fields"]}
        self.assertEqual(
            set(),
            declared - actual,
            "Typesense silently dropped fields from the collection schema.",
        )

    def test_a_document_is_accepted(self):
        self.make("accepted", "Accepted", body="hello world")
        self.flush()
        # The site root is indexed alongside it: creating content modifies its
        # container, and the container here is the portal.
        titles = [
            hit["document"]["Title"]
            for hit in self.raw_search(q="*", query_by="Title", per_page=50)["hits"]
        ]
        self.assertIn("Accepted", titles)

    def test_the_site_root_is_accepted(self):
        """It has no workflow state and no position in a parent."""
        self.make("trigger", "Trigger")
        self.flush()
        found = self.raw_search(q="*", per_page=50, query_by="Title")
        paths = [h["document"].get("path") for h in found["hits"]]
        self.assertIn("/plone", paths)


class TestFullTextSearch(RealTypesenseBase):

    def setUp(self):
        super().setUp()
        self.make("alpha", "Alpha Aardvark", body="superposition of states")
        self.make("beta", "Beta Aardvark", body="entanglement is spooky")
        self.make("gamma", "Gamma Zebra", body="nothing interesting here")
        self.flush()

    def test_a_word_from_the_body_finds_the_document(self):
        results = self.catalog.searchResults(SearchableText="superposition")
        self.assertEqual(["Alpha Aardvark"], self.titles(results))

    def test_a_word_in_the_title_finds_several(self):
        results = self.catalog.searchResults(SearchableText="Aardvark")
        self.assertEqual(["Alpha Aardvark", "Beta Aardvark"], self.titles(results))

    def test_an_absent_word_finds_nothing(self):
        results = self.catalog.searchResults(SearchableText="rutabaga")
        self.assertEqual([], self.titles(results))

    def test_search_is_case_insensitive(self):
        results = self.catalog.searchResults(SearchableText="AARDVARK")
        self.assertEqual(2, len(results))

    def test_query_by_weights_is_accepted(self):
        """Question 9.3: the assembler always sends weights for SearchableText."""
        self.catalog.searchResults(SearchableText="Aardvark")  # must not raise
        response = self.raw_search(
            q="Aardvark",
            query_by="SearchableText,Title",
            query_by_weights="1,2",
        )
        self.assertEqual(2, response["found"])


class TestFilters(RealTypesenseBase):

    def setUp(self):
        super().setUp()
        self.make("doc", "Aardvark Doc")
        api.content.create(
            container=self.portal,
            type="News Item",
            id="news",
            title="Aardvark News",
        )
        self.flush()

    def test_portal_type_restricts_the_result(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", portal_type="News Item"
        )
        self.assertEqual(["Aardvark News"], self.titles(results))

    def test_a_value_list_matches_any(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", portal_type=["Document", "News Item"]
        )
        self.assertEqual(["Aardvark Doc", "Aardvark News"], self.titles(results))

    def test_negation_excludes(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", portal_type={"not": "News Item"}
        )
        self.assertEqual(["Aardvark Doc"], self.titles(results))

    def test_a_backticked_value_with_a_space_is_parsed(self):
        """`News Item` has a space; unquoted it would break the filter."""
        response = self.raw_search(
            q="*", filter_by="portal_type:=`News Item`", query_by="Title"
        )
        self.assertEqual(1, response["found"])


class TestSubtreeQueries(RealTypesenseBase):
    """The path_parents design, against a server that has no prefix operator."""

    def setUp(self):
        super().setUp()
        self.folder = api.content.create(
            container=self.portal, type="Folder", id="sub", title="Sub"
        )
        api.content.create(
            container=self.folder,
            type="Document",
            id="inside",
            title="Aardvark Inside",
        )
        self.make("outside", "Aardvark Outside")
        self.flush()

    def test_a_path_query_stays_inside_the_subtree(self):
        folder_path = "/".join(self.folder.getPhysicalPath())
        results = self.catalog.searchResults(
            SearchableText="Aardvark", path=folder_path
        )
        self.assertEqual(["Aardvark Inside"], self.titles(results))

    def test_depth_zero_matches_only_that_object(self):
        folder_path = "/".join(self.folder.getPhysicalPath())
        results = self.catalog.searchResults(
            SearchableText="Sub", path={"query": folder_path, "depth": 0}
        )
        self.assertEqual(["Sub"], self.titles(results))

    def test_path_parents_is_stored_as_an_array(self):
        response = self.raw_search(
            q="*", filter_by=f"path_parents:={exact_key('/plone/sub')}", query_by="Title",
            per_page=50,
        )
        self.assertGreaterEqual(response["found"], 2)  # the folder and its child


class TestSorting(RealTypesenseBase):

    def setUp(self):
        super().setUp()
        for title in ("Aardvark Charlie", "Aardvark Alpha", "Aardvark Bravo"):
            self.make(title.split()[-1].lower(), title)
        self.flush()

    def test_sorting_by_a_string_field_is_accepted(self):
        """sortable_title is declared sort:true; a real server may still refuse."""
        results = self.catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        self.assertEqual(
            ["Aardvark Alpha", "Aardvark Bravo", "Aardvark Charlie"],
            [brain.Title for brain in results],
        )

    def test_descending_reverses_it(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark",
            sort_on="sortable_title",
            sort_order="descending",
        )
        self.assertEqual(
            ["Aardvark Charlie", "Aardvark Bravo", "Aardvark Alpha"],
            [brain.Title for brain in results],
        )

    def test_sorting_by_a_numeric_field(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", sort_on="modified"
        )
        self.assertEqual(3, len(results))

    def test_relevance_sorting_needs_no_default_sorting_field(self):
        """The schema deliberately declares none; _text_match must still work."""
        response = self.raw_search(q="Aardvark", sort_by="_text_match:desc")
        self.assertEqual(3, response["found"])


class TestPagination(RealTypesenseBase):

    BULK_SIZE = 5
    TOTAL = 12

    def setUp(self):
        super().setUp()
        api.portal.set_registry_record(
            "plone.typesense.typesense_controlpanel.bulk_size", self.BULK_SIZE
        )
        for i in range(self.TOTAL):
            self.make(f"page-{i:02d}", f"Aardvark {i:02d}")
        self.flush()

    def test_the_total_is_the_real_total(self):
        results = self.catalog.searchResults(SearchableText="Aardvark")
        self.assertEqual(self.TOTAL, len(results))

    def test_every_result_is_reachable_across_pages(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        self.assertEqual(
            [f"Aardvark {i:02d}" for i in range(self.TOTAL)],
            [results[i].Title for i in range(len(results))],
        )

    def test_the_last_result_is_reachable_backwards(self):
        results = self.catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        self.assertEqual(f"Aardvark {self.TOTAL - 1:02d}", results[-1].Title)


class TestPermissionFiltering(RealTypesenseBase):

    def setUp(self):
        super().setUp()
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(
            ("Document",), ("simple_publication_workflow",)
        )
        public = self.make("public-doc", "Aardvark Public")
        api.content.transition(obj=public, transition="publish")
        self.make("private-doc", "Aardvark Private")
        self.flush()

    def test_anonymous_cannot_see_private_content(self):
        as_manager = self.titles(
            self.catalog.searchResults(SearchableText="Aardvark")
        )
        logout()
        try:
            as_anonymous = self.titles(
                self.catalog.searchResults(SearchableText="Aardvark")
            )
        finally:
            login(self.portal, TEST_USER_NAME)
            setRoles(self.portal, TEST_USER_ID, ["Manager"])

        self.assertIn("Aardvark Private", as_manager)
        self.assertEqual(["Aardvark Public"], as_anonymous)

    def test_allowed_roles_is_stored_as_an_array(self):
        response = self.raw_search(
            q="*",
            filter_by=f"exact_allowedRolesAndUsers:={exact_key('Anonymous')}",
            query_by="Title",
            per_page=50,
        )
        self.assertGreaterEqual(response["found"], 1)

    def test_unrestricted_search_sees_everything(self):
        results = self.catalog.unrestrictedSearchResults(
            SearchableText="Aardvark"
        )
        self.assertEqual(
            ["Aardvark Private", "Aardvark Public"], self.titles(results)
        )


class TestScopedKey(RealTypesenseBase):
    """A browser searches Typesense directly, with the key Plone gives to its user."""

    def setUp(self):
        super().setUp()
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(("Document",), ("simple_publication_workflow",))
        api.group.create(groupname="team")
        for name in ("jane", "joe", "kim"):
            api.user.create(username=name, email=f"{name}@example.com")
        api.group.add_user(groupname="team", username="kim")

        now = DateTime()
        dates = {"future": (now + 1, None), "expired": (now - 2, now - 1)}
        for name in ("public", "private", "for-jane", "for-team", *dates):
            effective, expires = dates.get(name, (None, None))
            page = self.make(name, "Aardvark", body=f"a superposition of states {name}")
            if name in ("public", *dates):
                api.content.transition(page, "publish")
                page.setEffectiveDate(effective or now - 2)
                page.setExpirationDate(expires)
            page.reindexObject()
        self.portal["for-jane"].manage_setLocalRoles("jane", ["Reader"])
        self.portal["for-team"].manage_setLocalRoles("team", ["Reader"])
        for name in ("for-jane", "for-team"):
            self.portal[name].reindexObjectSecurity()
        self.flush()

        self.admin = PLONE_TYPESENSE_REAL_FIXTURE.admin
        self.parent = self.admin.keys.create({
            "description": "plone.typesense test",
            "actions": ["documents:search"],
            "collections": [f'^{self.connector.collection_base_name}-[1-9][0-9]*$'],
        })
        self.addCleanup(lambda: self.admin.keys[self.parent["id"]].delete())
        PLONE_TYPESENSE_REAL_FIXTURE.configure(search_key=self.parent['value'])
        maintenance.reindex_site()
        self.collection_name = self.connector.current_collection
        self.flush()

    def tearDown(self):
        login(self.portal, TEST_USER_NAME)
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        super().tearDown()

    @staticmethod
    def set_registry(**settings):
        for name, value in settings.items():
            api.portal.set_registry_record(f"plone.typesense.typesense_controlpanel.{name}", value)

    def as_user(self, name):
        logout() if name is None else login(self.portal, name)

    def browser(self, key=None):
        if key is None:
            answer = self.portal.restrictedTraverse("@@typesense-scoped-search-key")()
            key = json.loads(answer)["key"]
        return typesense.Client({
            "nodes": [self.admin.config.nodes[0].url()],
            "api_key": key,
            "connection_timeout_seconds": 5,
            "num_retries": 0,
        })

    def hits(self, browser=None, **params):
        params = {"q": "*", "query_by": "Title,SearchableText", "per_page": 250, **params}
        documents = (browser or self.browser()).collections[self.collection_name].documents
        return documents.search(params)["hits"]

    def paths(self, browser=None, **params):
        return {hit["document"]["path"] for hit in self.hits(browser, **params)}

    def test_every_user_finds_the_same_as_in_plone(self):
        expected = {
            None: {"public"},
            "joe": {"public"},
            "jane": {"public", "for-jane"},
            "kim": {"public", "for-team"},
            TEST_USER_NAME: {"public", "private", "for-jane", "for-team", "future", "expired"},
        }
        for name, pages in expected.items():
            with self.subTest(name):
                self.as_user(name)
                everything = {brain.getPath() for brain in self.catalog.searchResults(path="/")}
                self.assertEqual({f"/plone/{page}" for page in pages}, everything & self.pages())
                self.assertEqual(everything, self.paths())
                self.assertEqual(everything & self.pages(), self.paths(q="superposition"))

    def pages(self):
        return {f"/plone/{name}" for name in self.portal.objectIds("Dexterity Item")} | {
            f"/plone/{name}" for name in self.portal.objectIds("Dexterity Container")
        }

    def test_a_withdrawn_page_disappears_for_keys_in_use(self):
        self.as_user(None)
        browser = self.browser()
        self.assertIn("/plone/public", self.paths(browser))
        self.as_user(TEST_USER_NAME)
        api.content.transition(self.portal["public"], "retract")
        self.flush()
        self.assertNotIn("/plone/public", self.paths(browser))

    def test_a_filter_cannot_find_more(self):
        self.as_user("jane")
        browser = self.browser()
        secret = api.content.get_uuid(self.portal["private"])
        allowed = self.paths(browser)
        roles = f"exact_allowedRolesAndUsers:={exact_key('Manager')}"
        for expression in (
            f"id:={secret}",
            roles,
            f"id:={secret} || {roles}",
            f"id:={secret}) || (id:={secret}",
            f") || (id:={secret}",
            "effectiveRange1:>0 || path_depth:>0",
        ):
            with self.subTest(expression):
                try:
                    self.assertLessEqual(self.paths(browser, filter_by=expression), allowed)
                except typesense.exceptions.RequestMalformed:
                    pass

    def test_nobody_can_list_who_may_see_an_item(self):
        self.as_user("jane")
        browser = self.browser()
        for field in ("allowedRolesAndUsers", "exact_allowedRolesAndUsers"):
            for params in ({"facet_by": field}, {"group_by": field}):
                with self.subTest(params), self.assertRaises(TypesenseClientError):
                    self.hits(browser, **params)
            with self.subTest(field), self.assertRaises(TypesenseClientError):
                self.hits(browser, q="jane", query_by=field)

    def test_the_key_is_only_for_searching_this_collection(self):
        self.as_user("jane")
        browser = self.browser()
        documents = browser.collections[self.collection_name].documents
        page = api.content.get_uuid(self.portal["public"])
        for forbidden in (
            documents[page].retrieve,
            documents[page].delete,
            documents.export,
            lambda: documents.create({"id": "new"}),
            browser.collections.retrieve,
        ):
            with self.assertRaises(typesense.exceptions.RequestUnauthorized):
                forbidden()

    def test_the_key_does_not_open_the_collection_of_another_site(self):
        public = self.collection().documents[api.content.get_uuid(self.portal["public"])]
        name = f"{self.collection_name}-other"
        schema = MappingAdapter(self.catalog).get_schema(name)
        self.admin.collections.create(schema)
        self.addCleanup(lambda: self.admin.collections[name].delete())
        document = {**public.retrieve(), "path": "/other/public"}
        self.admin.collections[name].documents.create(document)
        search = {"q": "*", "query_by": "Title", "per_page": 250}
        browser = self.browser()
        with self.assertRaises(typesense.exceptions.RequestUnauthorized):
            browser.collections[name].documents.search(search)
        with self.assertRaises(typesense.exceptions.RequestUnauthorized):
            browser.multi_search.perform({'searches': [{**search, 'collection': name}]}, {})

    def test_a_changed_or_expired_key_is_useless(self):
        self.as_user("jane")
        old = generate_scoped_search_key(self.parent["value"], self.collection_name, expires_at=1)
        params = {"filter_by": "path_depth:>0"}
        forged = _generate_scoped_key(self.parent["value"][:4] + "x" * 28, params)
        for key in (old, forged):
            with self.assertRaises(typesense.exceptions.RequestUnauthorized):
                self.hits(self.browser(key))

    def test_deleting_the_search_key_locks_out_all_browsers(self):
        parent = self.admin.keys.create({
            "description": "plone.typesense test",
            "actions": ["documents:search"],
            "collections": [".*"],
        })
        browser = self.browser(generate_scoped_search_key(parent["value"], self.collection_name))
        self.assertTrue(self.hits(browser))
        self.admin.keys[parent["id"]].delete()
        with self.assertRaises(typesense.exceptions.RequestUnauthorized):
            self.hits(browser)

    def test_a_hit_has_the_metadata_columns_of_the_catalog(self):
        (hit,) = self.hits(q="public")
        document = hit["document"]
        self.assertEqual(("Aardvark", "/plone/public"), (document["Title"], document["path"]))
        self.assertLessEqual({*document}, {"id", "path", *self.catalog.schema()})
        self.assertNotIn("SearchableText", document)
        self.assertNotIn("allowedRolesAndUsers", document)
        (other,) = self.hits(q="public", include_fields="SearchableText,allowedRolesAndUsers")
        self.assertEqual(document, other["document"])

    def test_the_control_panel_decides_about_snippets(self):
        fields = {"highlight_fields": "SearchableText", "highlight_full_fields": "SearchableText"}
        (hit,) = self.hits(q="public", **fields)
        self.assertFalse(hit["highlights"])
        self.set_registry(highlight=True)
        (hit,) = self.hits(q="public", **fields)
        self.assertIn("<mark>public</mark>", json.dumps(hit["highlights"]))
        self.assertNotIn('"value', json.dumps(hit))

    def test_a_field_without_an_index_does_not_stall_the_search(self):
        (hit,) = self.hits(q="public", highlight_fields="path")
        self.assertEqual("/plone/public", hit["document"]["path"])


class TestPrivateFieldsInTheBrowser(RealTypesenseBase):
    def setUp(self):
        super().setUp()
        self.portal.portal_types._setObject(
            "person",
            DexterityFTI(
                "person",
                model_source=MODEL,
                klass="plone.dexterity.content.Item",
                behaviors=("plone.basic", "plone.textindexer"),
            ),
        )
        self.catalog._catalog.addIndex("salary", FieldIndex("salary"))
        self.connector.clear()
        api.content.create(
            self.portal, "person", id="jane", title="Jane", motto="carpe", salary="geheim93"
        )
        self.flush()
        # A rebuild would refuse the index "salary", but these documents never had the value.
        remember_removed_fields(self.catalog, get_private_fields())

    def test_a_hit_names_them_and_nobody_can_guess_them(self):
        keys = PLONE_TYPESENSE_REAL_FIXTURE.admin.keys
        parent = keys.create({
            "description": "plone.typesense test",
            "actions": ["documents:search"],
            "collections": [".*"],
        })
        self.addCleanup(lambda: keys[parent["id"]].delete())
        name = self.connector.current_collection
        documents = typesense.Client({
            "nodes": [self.connector.get_client().config.nodes[0].url()],
            "api_key": generate_scoped_search_key(parent["value"], name),
            "num_retries": 0,
        }).collections[name].documents
        search = {"q": "carpe", "query_by": "SearchableText"}
        (hit,) = documents.search(search)["hits"]
        self.assertEqual(["grade", "salary"], hit["document"]["private_fields"])
        self.assertNotIn("geheim93", json.dumps(hit))
        self.assertEqual(0, documents.search({**search, "q": "geheim93"})["found"])
        self.assertEqual(
            0, documents.search({**search, "filter_by": "SearchableText:geheim*"})["found"]
        )
        for field in ("salary", "exact_salary", "sort_salary"):
            with self.assertRaises(TypesenseClientError):
                documents.search({**search, "filter_by": f"{field}:>0"})


class TestWritePath(RealTypesenseBase):
    """Bulk import, partial update and delete, against the real API."""

    def test_a_batch_is_imported_in_one_request(self):
        for i in range(4):
            self.make(f"bulk-{i}", f"Bulk {i}")
        self.flush()
        self.assertEqual(5, self.raw_search(q="*", query_by="Title")["found"])

    def test_editing_updates_the_document(self):
        obj = self.make("editme", "Before")
        self.flush()
        obj.title = "After"
        obj.reindexObject()
        self.flush()
        titles = [
            hit["document"]["Title"]
            for hit in self.raw_search(q="*", query_by="Title", per_page=50)["hits"]
        ]
        self.assertIn("After", titles)
        self.assertNotIn("Before", titles)

    def test_a_workflow_transition_updates_by_query(self):
        """documents.update() with filter_by is Typesense's update-by-query."""
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(
            ("Document",), ("simple_publication_workflow",)
        )
        obj = self.make("publishme", "Publish Me")
        self.flush()
        api.content.transition(obj=obj, transition="publish")
        self.flush()

        uuid = api.content.get_uuid(obj)
        document = self.collection().documents[uuid].retrieve()
        self.assertEqual("published", document["review_state"])

    def test_deleting_content_removes_the_document(self):
        obj = self.make("deleteme", "Delete Me")
        self.flush()
        uuid = api.content.get_uuid(obj)
        api.content.delete(obj=obj, check_linkintegrity=False)
        self.flush()

        response = self.raw_search(
            q="*", filter_by=f"id:=`{uuid}`", query_by="Title"
        )
        self.assertEqual(0, response["found"])


    def test_many_documents_are_deleted_at_once(self):
        """Their ids do not fit into one URL."""
        ids = [f"{number:032x}" for number in range(300)]
        self.connector.index([{"id": id_, "Title": "Many"} for id_ in ids])
        self.connector.delete(ids[1:])
        self.assertEqual(1, self.raw_search(q="Many", query_by="Title")["found"])

    def test_a_rebuild_replaces_the_collection(self):
        self.make("kept", "Kept")
        self.flush()
        before = self.collection().retrieve()["name"]
        maintenance.reindex_site()
        self.assertNotEqual(before, self.collection().retrieve()["name"])
        names = {collection["name"] for collection in PLONE_TYPESENSE_REAL_FIXTURE.admin.collections.retrieve()}
        self.assertNotIn(before, names)
        self.assertEqual(["Kept"], self.titles(self.catalog(Title="kept")))

    def test_drift_is_repaired(self):
        obj = self.make("drift", "Drift")
        self.flush()
        uuid = api.content.get_uuid(obj)
        self.assertEqual(0, maintenance.synchronize()["outdated"])
        self.connector.update([{"id": uuid, "allowedRolesAndUsers": ["Manager"]}])
        self.connector.index([{"id": "orphan", "Title": "Orphan", "path": "/plone/orphan"}])
        result = maintenance.synchronize()
        self.assertEqual((1, 1), (result["outdated"], result["orphans"]))
        self.assertEqual(0, maintenance.synchronize()["outdated"])

    def test_documents_that_were_not_sent_are_hidden(self):
        kept, changed = self.make("kept", "Same word"), self.make("changed", "Same word")
        self.flush()
        with (
            mock.patch.object(self.connector, "index", side_effect=TypesenseClientError),
            self.assertLogs("plone.typesense", "ERROR"),
        ):
            changed.reindexObject()
            self.flush()
        found = self.catalog(Title="word", sort_on="sortable_title")
        self.assertEqual([kept.getId()], [brain.getId for brain in found])

    def test_tags_with_unusual_line_separators(self):
        tags = ("one\u2028two", "one\u2029two", "one\x85two")
        self.make("page", "Aardvark", subject=tags)
        self.flush()
        manager = getUtility(ITypesenseManager)
        exported = manager._export("", ["Subject"])
        self.assertIn(sorted(tags), [sorted(page.get("Subject") or ()) for page in exported])

    def test_text_that_only_some_may_view(self):
        page = self.make("page", "Aardvark", body="zimtschnecke")
        self.flush()
        documents = self.collection().documents
        for viewers, found in ((["Manager"], []), (["Anonymous"], ["Aardvark"])):
            page.manage_permission("Access contents information", ["Anonymous"])
            page.manage_permission("View", viewers)
            page.reindexObjectSecurity()
            self.flush()
            stored = json.dumps(documents[api.content.get_uuid(page)].retrieve())
            self.assertEqual(bool(found), "zimtschnecke" in stored)
            search = {"q": "zimtschnecke", "query_by": "SearchableText,Title,Description"}
            self.assertEqual(len(found), self.raw_search(**search)["found"])
            logout()
            self.assertEqual(found, self.titles(self.catalog(SearchableText="zimtschnecke")))
            self.assertEqual(["Aardvark"], self.titles(self.catalog(SearchableText="aardvark")))
            login(self.portal, TEST_USER_NAME)

    def test_a_retraction_that_typesense_rejects_is_hidden(self):
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(("Document",), ("simple_publication_workflow",))
        page = self.make("page", "Aardvark")
        api.content.transition(page, "publish")
        self.flush()
        uuid = api.content.get_uuid(page)
        # Plone does not send this field, so Typesense refuses to replace a document.
        ids = maintenance.typesense_uids(self.connector)
        self.connector.update([{"id": id_, "required": "yes"} for id_ in ids])
        dropped, required = {"name": "required", "drop": True}, {"name": "required", "type": "string"}
        admin_collection = PLONE_TYPESENSE_REAL_FIXTURE.admin.collections[self.connector.current_collection]
        admin_collection.update({"fields": [dropped, required]})
        with self.assertLogs("plone.typesense", "ERROR"):
            api.content.transition(page, "retract")
            page.reindexObject()
            self.flush()
        stored = self.collection().documents[uuid]
        self.assertEqual("published", stored.retrieve()["review_state"])
        logout()
        for query in ({}, {"sort_on": "getObjPositionInParent"}):
            self.assertEqual([], self.titles(self.catalog(Title="aardvark", **query)))

        login(self.portal, TEST_USER_NAME)
        admin_collection.update({"fields": [dropped]})
        self.make("other", "Other")
        self.flush()
        self.assertEqual("private", stored.retrieve()["review_state"])
        self.assertEqual(["Aardvark"], self.titles(self.catalog(Title="aardvark")))
        logout()
        self.assertEqual([], self.titles(self.catalog(Title="aardvark")))


class TestUnknownDocuments(RealTypesenseBase):
    """Typesense can have a document that portal_catalog does not know."""

    def test_it_is_loaded_without_its_text(self):
        doc = self.make("doc", "Aardvark", body="a superposition of states")
        self.flush()
        documents = self.collection().documents
        known = documents[api.content.get_uuid(doc)].retrieve()
        self.connector.index([{**known, 'id': 'unknown', 'path': '/plone/unknown'}])
        brains = self.catalog.unrestrictedSearchResults(SearchableText="superposition")
        (brain,) = [brain for brain in brains if brain.getPath() == "/plone/unknown"]
        self.assertEqual("Aardvark", brain.Title)
        self.assertNotIn("SearchableText", brain)


class TestLongTexts(RealTypesenseBase):
    """A PDF file can have more words than Typesense knows positions, those are 16 bit numbers."""

    def setUp(self):
        super().setUp()
        # Only a word that is also in the first part of the text loses its later positions.
        words = ["the" if number % 10 == 0 else f"w{number % 999}" for number in range(120_000)]
        for position, word in ((11, "early"), (66_001, "late"), (119_991, "last")):
            words[position] = word
        # The first part of the text ends between two of these words.
        self.edge = [f"edge{number}" for number in range(20)]
        words[WORDS_PER_PART - 10 : WORDS_PER_PART + 10] = self.edge
        self.make("long", "Long", body=" ".join(words))
        self.flush()

    def found(self, text):
        return len(self.catalog(SearchableText=text))

    def test_phrases_are_found_everywhere(self):
        edges = [" ".join(self.edge[n : n + 2]) for n in range(19)]
        for phrase in ("the early", "the late", "the last", *edges):
            self.assertEqual(1, self.found(f'"{phrase}"'), phrase)
        self.assertEqual(0, self.found('"early late"'))
        self.assertEqual(0, self.found('the AND NOT "the last"'))

    def test_words_from_different_parts_are_found_together(self):
        for text in ("early last", '"the early" last', "early AND las*", "nothing OR last"):
            self.assertEqual(1, self.found(text), text)
        self.assertEqual(0, self.found("early AND NOT last"))

    def test_the_text_can_change(self):
        self.portal["long"].text = RichTextValue("<p>short now</p>", "text/html", "text/html")
        self.portal["long"].reindexObject()
        self.flush()
        self.assertEqual((0, 1), (self.found("late"), self.found('"short now"')))

    def test_a_snippet_comes_from_the_part_that_matches(self):
        prefix = "plone.typesense.typesense_controlpanel"
        api.portal.set_registry_record(f"{prefix}.highlight", True)
        self.assertIn("<mark>last</mark>", self.catalog(SearchableText="last")[0].Description)


class TestHighlighting(RealTypesenseBase):
    """Question 9.3: the highlight_* parameters, on a real server."""

    def setUp(self):
        super().setUp()
        prefix = "plone.typesense.typesense_controlpanel"
        api.portal.set_registry_record(f"{prefix}.highlight", True)
        self.make("hl", "Highlight Me", body="a superposition of states")
        self.flush()

    def test_highlight_parameters_are_accepted(self):
        response = self.raw_search(
            q="superposition",
            query_by="SearchableText",
            highlight_fields="SearchableText",
            highlight_start_tag="<mark>",
            highlight_end_tag="</mark>",
        )
        self.assertEqual(1, response["found"])
        self.assertTrue(response["hits"][0].get("highlights"))

    def test_a_search_through_the_catalog_returns_a_snippet(self):
        results = self.catalog.searchResults(SearchableText="superposition")
        self.assertEqual(1, len(results))
        self.assertIn("<mark>", json.dumps(results[0].Description))
