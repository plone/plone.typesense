"""End-to-end coverage of the read path: Plone query in, Typesense out.

These drive ``portal_catalog`` against the Typesense-protocol fake and assert
on the search parameters Plone sends and the brains it gets back.  The write
path is covered by test_end_to_end_indexing.py; this is the other half of the
loop.
"""

from plone import api
from plone.app.testing import TEST_USER_ID
from plone.app.testing import TEST_USER_NAME
from plone.app.testing import login
from plone.app.testing import logout
from plone.app.testing import setRoles
from zope.component import getUtility

from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase


class TypesenseSearchBase(TypesenseEndToEndBase):
    """Content that is indexed, plus helpers to inspect what was searched."""

    def last_search(self):
        """The query parameters of the most recent search request."""
        for method, path, _body, params in reversed(self.server.requests):
            if method == "GET" and path.rstrip("/").endswith("/documents/search"):
                return {k: v[0] for k, v in params.items()}
        return None

    def searches(self):
        return [
            {k: v[0] for k, v in params.items()}
            for method, path, _body, params in self.server.requests
            if method == "GET" and path.rstrip("/").endswith("/documents/search")
        ]

    def make(self, id_, **kw):
        return api.content.create(
            container=self.portal, type="Document", id=id_, **kw
        )


class TestSearchGoesToTypesense(TypesenseSearchBase):

    def test_a_searchable_text_query_becomes_q_and_query_by(self):
        self.make("findme", title="Findme Aardvark")
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        catalog.searchResults(SearchableText="Aardvark")

        search = self.last_search()
        self.assertIsNotNone(search, "No search was issued to Typesense.")
        self.assertEqual("Aardvark", search["q"])
        self.assertIn("SearchableText", search["query_by"])

    def test_search_returns_the_matching_brain(self):
        self.make("hovercraft", title="My Hovercraft", description="full of eels")
        self.make("other", title="Something Else")
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(SearchableText="Hovercraft")

        titles = [brain.Title for brain in results]
        self.assertIn("My Hovercraft", titles)
        self.assertNotIn("Something Else", titles)

    def test_result_length_matches_typesense_found(self):
        for i in range(3):
            self.make(f"match-{i}", title=f"Aardvark {i}")
        self.make("nomatch", title="Zebra")
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(SearchableText="Aardvark")
        self.assertEqual(3, len(results))

    def test_a_query_with_no_typesense_only_index_stays_in_the_catalog(self):
        """Only queries touching a Typesense-only index are routed."""
        self.make("plain", title="Plain")
        self.flush()
        before = len(self.searches())

        catalog = api.portal.get_tool("portal_catalog")
        catalog.searchResults(portal_type="Document")

        self.assertEqual(
            before,
            len(self.searches()),
            "A pure portal_type query was sent to Typesense even though no "
            "Typesense-only index is involved.",
        )


class TestFilters(TypesenseSearchBase):

    def test_portal_type_becomes_a_filter(self):
        self.make("doc", title="Aardvark Doc")
        api.content.create(
            container=self.portal,
            type="News Item",
            id="news",
            title="Aardvark News",
        )
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(
            SearchableText="Aardvark", portal_type="News Item"
        )

        search = self.last_search()
        self.assertIn("portal_type", search.get("filter_by", ""))
        self.assertEqual(["Aardvark News"], [b.Title for b in results])

    def test_a_negation_query_excludes_the_named_value(self):
        self.make("doc", title="Aardvark Doc")
        api.content.create(
            container=self.portal,
            type="News Item",
            id="news",
            title="Aardvark News",
        )
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(
            SearchableText="Aardvark",
            portal_type={"not": "News Item"},
        )

        self.assertIn(":!=", self.last_search().get("filter_by", ""))
        titles = [b.Title for b in results]
        self.assertIn("Aardvark Doc", titles)
        self.assertNotIn("Aardvark News", titles)

    def test_a_path_query_restricts_to_the_subtree(self):
        folder = api.content.create(
            container=self.portal, type="Folder", id="sub", title="Sub"
        )
        api.content.create(
            container=folder, type="Document", id="inside", title="Aardvark Inside"
        )
        self.make("outside", title="Aardvark Outside")
        self.flush()

        catalog = api.portal.get_tool("portal_catalog")
        folder_path = "/".join(folder.getPhysicalPath())
        results = catalog.searchResults(
            SearchableText="Aardvark", path=folder_path
        )

        titles = [b.Title for b in results]
        self.assertIn("Aardvark Inside", titles)
        self.assertNotIn(
            "Aardvark Outside",
            titles,
            "The path filter did not restrict the search to the subtree. "
            f"filter_by={self.last_search().get('filter_by')!r}",
        )


class TestSorting(TypesenseSearchBase):

    def _titles(self, **kw):
        catalog = api.portal.get_tool("portal_catalog")
        return [b.Title for b in catalog.searchResults(**kw)]

    def setUp(self):
        super().setUp()
        for title in ("Aardvark Charlie", "Aardvark Alpha", "Aardvark Bravo"):
            self.make(title.split()[-1].lower(), title=title)
        self.flush()

    def test_sort_on_becomes_sort_by(self):
        self._titles(SearchableText="Aardvark", sort_on="sortable_title")
        self.assertEqual(
            "sortable_title:asc,_text_match:desc",
            self.last_search().get("sort_by"),
        )

    def test_sort_order_descending_is_honoured(self):
        self._titles(
            SearchableText="Aardvark",
            sort_on="sortable_title",
            sort_order="descending",
        )
        self.assertTrue(
            self.last_search().get("sort_by", "").startswith("sortable_title:desc")
        )

    def test_results_come_back_in_the_requested_order(self):
        titles = self._titles(SearchableText="Aardvark", sort_on="sortable_title")
        self.assertEqual(
            ["Aardvark Alpha", "Aardvark Bravo", "Aardvark Charlie"], titles
        )

    def test_descending_reverses_the_order(self):
        titles = self._titles(
            SearchableText="Aardvark",
            sort_on="sortable_title",
            sort_order="descending",
        )
        self.assertEqual(
            ["Aardvark Charlie", "Aardvark Bravo", "Aardvark Alpha"], titles
        )


class TestPagination(TypesenseSearchBase):
    """Results past the first bulk have to trigger a second request."""

    BULK_SIZE = 5
    TOTAL = 12

    def setUp(self):
        super().setUp()
        api.portal.set_registry_record(
            "plone.typesense.typesense_controlpanel.bulk_size", self.BULK_SIZE
        )
        for i in range(self.TOTAL):
            self.make(f"page-{i:02d}", title=f"Aardvark {i:02d}")
        self.flush()

    def test_per_page_follows_bulk_size(self):
        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(SearchableText="Aardvark")
        self.assertEqual(self.TOTAL, len(results))
        self.assertEqual(str(self.BULK_SIZE), self.last_search().get("per_page"))
        self.assertEqual("1", self.last_search().get("page"))

    def test_reading_past_the_first_bulk_fetches_the_next_page(self):
        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        before = len(self.searches())

        brain = results[self.BULK_SIZE + 1]

        self.assertGreater(
            len(self.searches()),
            before,
            "Reading past the first bulk did not fetch another page.",
        )
        self.assertEqual("2", self.last_search().get("page"))
        self.assertEqual("Aardvark 06", brain.Title)

    def test_every_result_is_reachable(self):
        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        titles = [results[i].Title for i in range(len(results))]
        self.assertEqual(
            [f"Aardvark {i:02d}" for i in range(self.TOTAL)], titles
        )

    def test_negative_indexing_reaches_the_last_result(self):
        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )
        self.assertEqual(f"Aardvark {self.TOTAL - 1:02d}", results[-1].Title)


class TestPermissionFiltering(TypesenseSearchBase):
    """A restricted search must apply allowedRolesAndUsers as a filter."""

    def setUp(self):
        super().setUp()
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(
            ("Document",), ("simple_publication_workflow",)
        )
        self.public = self.make("public-doc", title="Aardvark Public")
        api.content.transition(obj=self.public, transition="publish")
        self.private = self.make("private-doc", title="Aardvark Private")
        self.flush()

    def test_restricted_search_sends_an_allowed_roles_filter(self):
        catalog = api.portal.get_tool("portal_catalog")
        catalog.searchResults(SearchableText="Aardvark")
        self.assertIn(
            "allowedRolesAndUsers",
            self.last_search().get("filter_by", ""),
            "A permission-checked search did not filter on "
            "allowedRolesAndUsers, so Typesense would leak private content.",
        )

    def test_anonymous_sees_fewer_results_than_a_manager(self):
        catalog = api.portal.get_tool("portal_catalog")
        as_manager = [b.Title for b in catalog.searchResults(
            SearchableText="Aardvark"
        )]

        logout()
        try:
            as_anonymous = [b.Title for b in catalog.searchResults(
                SearchableText="Aardvark"
            )]
        finally:
            login(self.portal, TEST_USER_NAME)
            setRoles(self.portal, TEST_USER_ID, ["Manager"])

        self.assertIn("Aardvark Private", as_manager)
        self.assertNotIn(
            "Aardvark Private",
            as_anonymous,
            "An anonymous search returned private content from Typesense.",
        )
        self.assertIn("Aardvark Public", as_anonymous)
        self.assertGreater(len(as_manager), len(as_anonymous))

    def test_unrestricted_search_does_not_filter_by_permission(self):
        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.unrestrictedSearchResults(SearchableText="Aardvark")
        self.assertNotIn(
            "allowedRolesAndUsers", self.last_search().get("filter_by", "")
        )
        self.assertIn("Aardvark Private", [b.Title for b in results])


class TestSearchFailureFallsBackToTheCatalog(TypesenseSearchBase):
    """Typesense being down must not take the site down."""

    def test_a_broken_search_falls_back_to_portal_catalog(self):
        self.make("fallback", title="Aardvark Fallback")
        self.flush()

        manager = getUtility(ITypesenseManager)
        self.assertFalse(
            manager.raise_search_exception,
            "raise_search_exception must default to off.",
        )

        # Point the connector at a port nothing is listening on.
        api.portal.set_registry_record(
            "plone.typesense.typesense_controlpanel.port", "1"
        )
        self.connector.data.client = None

        catalog = api.portal.get_tool("portal_catalog")
        results = catalog.searchResults(SearchableText="Aardvark")

        self.assertIn("Aardvark Fallback", [b.Title for b in results])
