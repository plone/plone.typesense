"""Exercise the published Classic and REST settings as real Plone users."""

import unittest
from unittest import mock

import transaction

from plone.app.testing import TEST_USER_ID, TEST_USER_NAME, TEST_USER_PASSWORD, setRoles
from plone.testing.zope import Browser
from plone.typesense import maintenance
from plone.typesense.global_utilities.typesense import TypesenseConnector
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.utils import REGISTRY_PREFIX

SERVER_FIELDS = {
    "host",
    "port",
    "protocol",
    "additional_nodes",
    "collection",
    "api_key",
    "search_api_key",
}


class TestControlpanelAccess(unittest.TestCase):
    layer = PLONE_TYPESENSE_FUNCTIONAL_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        self.portal.manage_permission("plone.restapi: Use REST API", ["Anonymous"])
        self.registry = self.portal.portal_registry
        self.url = self.portal.absolute_url()
        self.browser = Browser(self.layer["app"]).testapp
        self.browser.authorization = ("Basic", (TEST_USER_NAME, TEST_USER_PASSWORD))
        self.api_headers = {"Accept": "application/json"}

    def as_role(self, role):
        setRoles(self.portal, TEST_USER_ID, [role])
        transaction.commit()

    def assert_no_server_records(self):
        for name in SERVER_FIELDS:
            self.assertNotIn(f"{REGISTRY_PREFIX}.{name}", self.registry)

    def test_classic_controlpanel_as_manager(self):
        self.as_role("Manager")
        url = f"{self.url}/@@typesense_controlpanel-controlpanel"
        page = self.browser.get(url)
        form = page.forms["form"]
        for name in SERVER_FIELDS:
            self.assertNotIn(f"form.widgets.{name}", form.fields)
        form["form.widgets.bulk_size"] = "17"
        data = form.submit_fields("form.buttons.save")
        data.extend((f"form.widgets.{name}", "not-allowed") for name in SERVER_FIELDS)
        self.browser.post(url, data)
        self.assertEqual(17, self.registry[f"{REGISTRY_PREFIX}.bulk_size"])
        self.assert_no_server_records()

    def test_classic_backend_errors_are_not_displayed_or_logged(self):
        self.as_role("Manager")
        url = f"{self.url}/@@typesense_controlpanel-controlpanel"
        error = RuntimeError("private backend detail")
        with (
            mock.patch.object(maintenance, "rebuild", side_effect=error),
            mock.patch.object(TypesenseConnector, "get_client", side_effect=error),
            self.assertLogs("plone.typesense", level="ERROR") as logs,
        ):
            for action in ("clear_and_rebuild", "test_connection"):
                form = self.browser.get(url).forms["form"]
                page = form.submit(f"form.buttons.{action}").follow()
                self.assertIn("Typesense request failed", page.text)
                self.assertNotIn(str(error), page.text)
        self.assertNotIn(str(error), "".join(logs.output))

    def test_classic_controlpanel_as_site_administrator(self):
        self.as_role("Site Administrator")
        url = f"{self.url}/@@typesense_controlpanel-controlpanel"
        page = self.browser.get(url, status=302)
        self.assertIn("Unauthorized", page.text)
        response = self.browser.post(url, {"form.widgets.host": "not-allowed"}, status=302)
        self.assertIn("Unauthorized", response.text)
        self.assert_no_server_records()

    def test_rest_controlpanel(self):
        url = f"{self.url}/@controlpanels/typesense_controlpanel"
        for role, size in (("Manager", 17), ("Site Administrator", 18)):
            with self.subTest(role=role):
                self.as_role(role)
                panel = self.browser.get(url, headers=self.api_headers).json
                for fields in (panel["schema"]["properties"], panel["data"]):
                    self.assertIn("bulk_size", fields)
                    self.assertFalse(SERVER_FIELDS.intersection(fields))
                data = dict.fromkeys(SERVER_FIELDS, "not-allowed")
                data["bulk_size"] = size
                self.browser.patch_json(url, data, headers=self.api_headers, status=204)
                self.assertEqual(size, self.registry[f"{REGISTRY_PREFIX}.bulk_size"])
                self.assert_no_server_records()

    def test_rest_rebuild_failure_only_reports_safe_messages(self):
        url = f"{self.url}/@controlpanels/typesense_controlpanel"
        self.registry[f"{REGISTRY_PREFIX}.enabled"] = False
        self.as_role("Site Administrator")
        for error, message in (
            (RuntimeError("private backend detail"), "Typesense request failed"),
            (maintenance.RejectedDocuments(3), "Typesense did not store 3 documents"),
        ):
            with mock.patch.object(maintenance, "rebuild", side_effect=error):
                response = self.browser.patch_json(
                    url, {"enabled": True}, headers=self.api_headers, status=500
                )
                self.assertIn(message, response.json["message"])
                self.assertNotIn("private backend detail", response.text)

    def test_rest_registry_as_manager(self):
        self.as_role("Manager")
        url = f"{self.url}/@registry"
        result = self.browser.get(f"{url}?q={REGISTRY_PREFIX}.", headers=self.api_headers).json
        names = {item["name"] for item in result["items"]}
        self.assertIn(f"{REGISTRY_PREFIX}.bulk_size", names)
        for name in SERVER_FIELDS:
            key = f"{REGISTRY_PREFIX}.{name}"
            self.assertNotIn(key, names)
            read = self.browser.get(f"{url}/{key}", headers=self.api_headers, expect_errors=True)
            self.assertEqual("KeyError", read.json["type"])
            write = self.browser.patch_json(
                url, {key: "not-allowed"}, headers=self.api_headers, expect_errors=True
            )
            self.assertEqual("NotImplementedError", write.json["type"])
        self.assert_no_server_records()

    def test_rest_registry_as_site_administrator(self):
        self.as_role("Site Administrator")
        url = f"{self.url}/@registry"
        self.browser.get(f"{url}?q={REGISTRY_PREFIX}.", headers=self.api_headers, status=401)
        self.browser.patch_json(
            url, {f"{REGISTRY_PREFIX}.host": "not-allowed"}, headers=self.api_headers, status=401
        )
        self.assert_no_server_records()
