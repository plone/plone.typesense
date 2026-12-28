"""Tests for scoped search key generation."""

import base64
import json
import time
import unittest
from unittest.mock import patch

from plone import api
from plone.app.testing import TEST_USER_ID, TEST_USER_NAME, login, logout

from plone.typesense import maintenance
from plone.typesense.indexes import exact_key
from plone.typesense.interfaces import Unsupported
from plone.typesense.queueprocessor import remember_unsent
from plone.typesense.read_permissions import remember_removed_fields
from plone.typesense.scoped_search import (
    KEY_LIFETIME,
    OutdatedCollection,
    _generate_scoped_key,
    generate_scoped_search_key,
)
from plone.typesense.tests.test_end_to_end_indexing import PREFIX, TypesenseEndToEndBase

READ_PERMISSIONS = "plone.typesense.read_permissions"


class TestGenerateScopedKey(unittest.TestCase):
    """Test scoped key generation."""

    def test_generates_base64_key(self):
        key = _generate_scoped_key(
            "test-search-key-12345",
            {"filter_by": "allowedRolesAndUsers:=[`Anonymous`]", "collection": "content"},
        )
        # Result should be valid base64
        decoded = base64.b64decode(key)
        self.assertIsInstance(decoded, bytes)

    def test_key_contains_params(self):
        params = {
            "filter_by": "allowedRolesAndUsers:=[`Anonymous`]",
            "collection": "content",
        }
        key = _generate_scoped_key("test-search-key-12345", params)
        decoded = base64.b64decode(key).decode("utf-8")
        # The decoded key should contain the JSON params
        self.assertIn("allowedRolesAndUsers", decoded)
        self.assertIn("content", decoded)

    def test_different_keys_produce_different_results(self):
        params = {"filter_by": "allowedRolesAndUsers:=[`Anonymous`]"}
        key1 = _generate_scoped_key("key-aaaa-1111", params)
        key2 = _generate_scoped_key("key-bbbb-2222", params)
        self.assertNotEqual(key1, key2)

    def test_different_params_produce_different_results(self):
        key = "test-search-key-12345"
        key1 = _generate_scoped_key(key, {"filter_by": "allowedRolesAndUsers:=[`Anonymous`]"})
        key2 = _generate_scoped_key(key, {"filter_by": "allowedRolesAndUsers:=[`Member`]"})
        self.assertNotEqual(key1, key2)

    def test_deterministic(self):
        key = "test-search-key-12345"
        params = {"filter_by": "allowedRolesAndUsers:=[`Anonymous`]"}
        key1 = _generate_scoped_key(key, params)
        key2 = _generate_scoped_key(key, params)
        self.assertEqual(key1, key2)

    def test_returns_string(self):
        key = _generate_scoped_key(
            "test-search-key-12345",
            {"filter_by": "test"},
        )
        self.assertIsInstance(key, str)

    def test_key_prefix_embedded(self):
        search_key = "abcd-search-key"
        key = _generate_scoped_key(search_key, {"filter_by": "test"})
        decoded = base64.b64decode(key).decode("utf-8")
        # The first 4 chars of the search key should appear after the HMAC digest
        self.assertIn("abcd", decoded)


class TestScopedSearchKeyView(TypesenseEndToEndBase):
    """What a browser gets from Plone, and what Typesense reads in it."""

    def setUp(self):
        super().setUp()
        api.portal.set_registry_record(f"{PREFIX}.search_api_key", "search-key-12345")
        maintenance.reindex_site()
        self.addCleanup(logout)

    def get(self):
        """Return the answer of the view and the search parameters in its key."""
        response = self.request.response
        response.setStatus(200)
        answer = json.loads(self.portal.restrictedTraverse("@@typesense-scoped-search-key")())
        decoded = base64.b64decode(answer.get("key", ""))
        return answer, json.loads(decoded[decoded.index(b"{") :]) if decoded else None

    def test_the_key_knows_the_roles_and_groups(self):
        api.group.create(groupname="editors")
        api.group.add_user(groupname="editors", username=TEST_USER_NAME)
        login(self.portal, TEST_USER_NAME)
        _answer, params = self.get()
        for name in (f"user:{TEST_USER_ID}", "user:editors", "Manager", "Anonymous"):
            self.assertIn(str(exact_key(name)), params["filter_by"], name)
        logout()
        _answer, params = self.get()
        self.assertIn(f"exact_allowedRolesAndUsers:=[{exact_key('Anonymous')}]", params["filter_by"])

    def test_only_who_may_see_inactive_content_gets_a_key_without_dates(self):
        self.assertNotIn("effectiveRange", self.get()[1]["filter_by"])
        logout()
        self.assertIn("effectiveRange", self.get()[1]["filter_by"])

    def test_the_key_expires(self):
        now = time.time()
        answer, params = self.get()
        self.assertEqual(answer["expires_at"], params["expires_at"])
        self.assertAlmostEqual(now + KEY_LIFETIME, answer["expires_at"], delta=5)

    def test_the_key_must_not_be_cached(self):
        self.get()
        self.assertEqual(
            "private, no-store", self.request.response.getHeader("Cache-Control")
        )

    def test_the_results_have_the_metadata_columns_of_the_catalog(self):
        fields = self.get()[1]["include_fields"].split(",")
        self.assertEqual(["id", "path", "private_fields"], fields[:3])
        columns = api.portal.get_tool("portal_catalog").schema()
        self.assertEqual({"path", "private_fields", *columns}, {*fields})

    def test_the_control_panel_decides_about_snippets(self):
        self.assertEqual("none", self.get()[1]["highlight_fields"])
        api.portal.set_registry_record(f"{PREFIX}.highlight", True)
        params = self.get()[1]
        self.assertEqual("Title,Description,SearchableText", params["highlight_fields"])
        self.assertEqual("none", params["highlight_full_fields"])

    def test_documents_with_old_permissions_are_hidden(self):
        catalog = api.portal.get_tool("portal_catalog")
        remember_unsent(catalog, {"retracted": {"/plone/retracted"}})
        self.assertIn("id:!=[`retracted`]", self.get()[1]["filter_by"])

    def test_there_is_no_key_without_a_complete_setup(self):
        for name, value in (("search_api_key", ""), ("enabled", False)):
            with self.subTest(name):
                before = api.portal.get_registry_record(f"{PREFIX}.{name}")
                api.portal.set_registry_record(f"{PREFIX}.{name}", value)
                answer, params = self.get()
                self.assertEqual(503, self.request.response.getStatus())
                self.assertIsNone(params)
                self.assertNotIn("key", answer)
                api.portal.set_registry_record(f"{PREFIX}.{name}", before)

    def test_there_is_no_key_if_the_filter_fails(self):
        with patch("plone.typesense.manager.TypesenseManager.get_visible_filter") as get_filter:
            get_filter.side_effect = Unsupported("test")
            answer, params = self.get()
        self.assertEqual(500, self.request.response.getStatus())
        self.assertEqual({"error"}, {*answer})
        self.assertIsNone(params)


class TestGenerateScopedSearchKey(TypesenseEndToEndBase):
    def setUp(self):
        super().setUp()
        maintenance.reindex_site()

    def test_raises_with_an_old_collection(self):
        remember_removed_fields(api.portal.get_tool("portal_catalog"), [("person", "salary")])
        generate_scoped_search_key("key-12345", "content")
        with (
            patch(f"{READ_PERMISSIONS}.get_private_fields", return_value={("person", "grade")}),
            self.assertRaises(OutdatedCollection),
        ):
            generate_scoped_search_key("key-12345", "content")

    def test_raises_without_search_key(self):
        for key in ("", None):
            with self.assertRaises(ValueError):
                generate_scoped_search_key(key, "content")

    def test_the_key_is_for_the_given_user(self):
        user = api.user.create(username="jane", email="jane@example.com")
        decoded = base64.b64decode(generate_scoped_search_key("key-12345", "content", user=user))
        self.assertIn(str(exact_key("user:jane")), decoded.decode())
        self.assertNotIn(str(exact_key("Manager")), decoded.decode())
        self.assertEqual(TEST_USER_ID, api.user.get_current().getId())


if __name__ == "__main__":
    unittest.main()
