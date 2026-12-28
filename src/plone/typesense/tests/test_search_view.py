"""Tests for the TypesenseSearchView."""

import unittest
from unittest.mock import MagicMock, patch

import transaction
from DateTime import DateTime
from plone import api
from plone.app.testing import TEST_USER_NAME, TEST_USER_PASSWORD, login, logout
from plone.testing.zope import Browser
from Products.ZCatalog.ZCatalog import ZCatalog

from plone.typesense.browser.search import TypesenseSearchView
from plone.typesense.global_utilities.typesense import TypesenseUnavailable
from plone.typesense.tests.test_end_to_end_indexing import PREFIX, TypesenseEndToEndBase

MANAGER = "plone.typesense.manager.TypesenseManager"


class TestTypesenseSearchView(unittest.TestCase):
    """Unit tests for the custom search view."""

    def _make_view(self, form=None):
        """Create a view instance with a mock request."""
        request = MagicMock()
        request.form = form or {}
        context = MagicMock()
        catalog = MagicMock()
        catalog.indexes.return_value = [
            "SearchableText", "allowedRolesAndUsers", "created", "effectiveRange", "path",
            "portal_type", "review_state",
        ]
        patcher = patch("plone.typesense.browser.search.api.portal.get_tool", return_value=catalog)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.catalog = catalog
        view = TypesenseSearchView(context, request)
        return view

    def test_build_query_simple(self):
        view = self._make_view({"SearchableText": "plone cms"})
        query = view._build_query()
        self.assertEqual(query["SearchableText"], "plone cms")

    def test_build_query_preserves_raw_text(self):
        """Ensure the search text is not mangled (no wildcards added)."""
        view = self._make_view({"SearchableText": "exact phrase search"})
        query = view._build_query()
        self.assertEqual(query["SearchableText"], "exact phrase search")
        self.assertNotIn("*", query["SearchableText"])

    def test_build_query_multiple_params(self):
        view = self._make_view({
            "SearchableText": "plone",
            "portal_type": "Document",
            "review_state": "published",
        })
        query = view._build_query()
        self.assertEqual(query["SearchableText"], "plone")
        self.assertEqual(query["portal_type"], "Document")
        self.assertEqual(query["review_state"], "published")

    def test_build_query_skips_empty_values(self):
        view = self._make_view({
            "SearchableText": "plone",
            "portal_type": "",
        })
        query = view._build_query()
        self.assertIn("SearchableText", query)
        self.assertNotIn("portal_type", query)

    def test_build_query_skips_internal_params(self):
        view = self._make_view({
            "SearchableText": "plone",
            "_authenticator": "abc123",
            "form.submitted": "1",
        })
        query = view._build_query()
        self.assertIn("SearchableText", query)
        self.assertNotIn("_authenticator", query)
        self.assertNotIn("form.submitted", query)

    def test_build_query_empty_form(self):
        view = self._make_view({})
        query = view._build_query()
        self.assertEqual(query, {})

    def test_search_term_property(self):
        view = self._make_view({"SearchableText": "my search"})
        self.assertEqual(view.search_term, "my search")

    def test_search_term_property_missing(self):
        view = self._make_view({})
        self.assertEqual(view.search_term, "")

    def test_batch_size_default(self):
        view = self._make_view({})
        self.assertEqual(view.batch_size, 20)

    def test_batch_size_from_request(self):
        view = self._make_view({"b_size": "50"})
        self.assertEqual(view.batch_size, 50)

    def test_batch_size_invalid(self):
        view = self._make_view({"b_size": "abc"})
        self.assertEqual(view.batch_size, 20)

    def test_batch_start_default(self):
        view = self._make_view({})
        self.assertEqual(view.batch_start, 0)

    def test_batch_start_from_request(self):
        view = self._make_view({"b_start": "40"})
        self.assertEqual(view.batch_start, 40)

    def test_results_empty_query_returns_empty(self):
        view = self._make_view({})
        results = view.results()
        self.assertEqual(results, [])

    def test_results_come_from_the_catalog_that_checks_permissions(self):
        view = self._make_view({"SearchableText": "test"})
        results = view.results()
        self.catalog.searchResults.assert_called_once_with(SearchableText="test")
        self.assertIs(self.catalog.searchResults.return_value, results)

    def test_only_criteria_and_batching_come_from_the_browser(self):
        wanted = {
            "SearchableText": "plone",
            "created": {"query": "2026/12/01", "range": "min"},
            "path_depth": 1,
            "b_start": "0",
            "b_size": "20",
            "sort_on": "created",
            "sort_order": "reverse",
            "sort_limit": "5",
        }
        unwanted = {
            "show_inactive": "1",
            "allowedRolesAndUsers": "Manager",
            "allowedRolesAndUsers_range": "min",
            "effectiveRange": "2000/01/01",
            "effectiveRange_usage": "range:min",
            "typesense_answer": "x",
            "unknown": "x",
        }
        self.assertEqual(wanted, self._make_view({**wanted, **unwanted})._build_query())
        self.assertEqual([], self._make_view(unwanted).results())


class TestInactiveContent(TypesenseEndToEndBase):
    """Plone decides who finds expired and future content, whatever the browser asks for."""

    def setUp(self):
        super().setUp()
        now = DateTime()
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(("Document",), ("simple_publication_workflow",))
        dates = {
            "current": {},
            "expired": {"expiration_date": now - 5},
            "future": {"effective_date": now + 5},
        }
        for name, values in dates.items():
            page = api.content.create(self.portal, "Document", name, title=f"{name} bagel")
            api.content.transition(page, "publish")
            for name_of_date, value in values.items():
                setattr(page, name_of_date, value)
            page.reindexObject()
        api.user.create(
            username="visitor", email="visitor@example.com", password=TEST_USER_PASSWORD
        )
        self.flush()
        self.addCleanup(logout)

    def find(self, **form):
        request = self.request.clone()
        request.form.update({"SearchableText": "bagel", **form})
        return sorted(brain.getId for brain in TypesenseSearchView(self.portal, request).results())

    def check(self):
        attempts = (
            {},
            {"show_inactive": "1"},
            {"show_inactive": "False"},
            {"show_inactive": True},
            {"show_inactive": False},
            {"effectiveRange": DateTime() - 100, "allowedRolesAndUsers": "Manager"},
            {"effectiveRange": {"query": DateTime(2000, 1, 1), "range": "min"}},
        )
        for form in attempts:
            with self.subTest(form):
                login(self.portal, TEST_USER_NAME)
                self.assertEqual(["current", "expired", "future"], self.find(**form))
                for change_user in (logout, lambda: login(self.portal, "visitor")):
                    change_user()
                    self.assertEqual(["current"], self.find(**form))

    def test_in_typesense(self):
        with patch.object(ZCatalog, "searchResults", side_effect=AssertionError("not used")):
            self.check()

    def test_without_typesense(self):
        with patch(f"{MANAGER}.search", side_effect=TypesenseUnavailable()):
            self.check()

    def test_in_portal_catalog(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        self.check()

    def test_python_code_can_still_ask_for_inactive_content(self):
        logout()
        catalog = api.portal.get_tool("portal_catalog")
        found = catalog(SearchableText="bagel", show_inactive=True)
        self.assertEqual(3, len(found))

    def test_the_http_response(self):
        transaction.commit()
        for form in ("", "&show_inactive=1", "&show_inactive:boolean=True", "&effectiveRange=2000"):
            browser = Browser(self.layer["app"])
            url = f"{self.portal.absolute_url()}/@@typesense-search"
            browser.open(f"{url}?SearchableText=bagel{form}")
            with self.subTest(form):
                self.assertEqual(1, browser.contents.count("mybrains object"))


if __name__ == "__main__":
    unittest.main()
