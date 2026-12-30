"""Server-owned nodes and credentials, site-specific retry settings."""

import json
import os
import unittest
from unittest.mock import patch

from zope.component import getUtility

from plone import api
from plone.typesense.global_utilities.typesense import ITypesenseConnector, TypesenseError
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING, TestCredentials

PREFIX = "plone.typesense.typesense_controlpanel"


class TestConnectionSettings(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.credentials = TestCredentials(self.addCleanup)
        self.credentials.configure(9111, additional_nodes=["https://secondary.example.org"])
        self.connector = getUtility(ITypesenseConnector)

    def test_nodes_come_only_from_the_private_file(self):
        with patch.dict(
            os.environ,
            TYPESENSE_HOST="foreign",
            TYPESENSE_PORT="1234",
            TYPESENSE_PROTOCOL="https",
            TYPESENSE_API_KEY="global",
        ):
            config = self.connector.get_client().config
            self.assertEqual(
                [node.host for node in config.nodes], ["127.0.0.1", "secondary.example.org"]
            )
            self.assertEqual(config.api_key, "test-key")
            self.assertEqual(self.connector.get_timeout, 10)
            self.assertEqual(self.connector.get_num_retries, 3)
            self.assertEqual(self.connector.get_retry_interval_seconds, 1.0)
            self.assertEqual(self.connector.get_healthcheck_interval_seconds, 60)

    def test_retry_settings_are_still_site_settings(self):
        for name, value in (
            ("num_retries", 5),
            ("retry_interval_seconds", 2.0),
            ("healthcheck_interval_seconds", 30),
            ("timeout", 15),
        ):
            api.portal.set_registry_record(f"{PREFIX}.{name}", value)
        config = self.connector.get_client().config
        self.assertEqual(config.num_retries, 5)
        self.assertEqual(config.retry_interval_seconds, 2.0)
        self.assertEqual(config.healthcheck_interval_seconds, 30)
        self.assertEqual(config.connection_timeout_seconds, 15)

    def test_rotated_keys_replace_the_cached_client(self):
        first = self.connector.get_client()
        self.assertIs(first, self.connector.get_client())
        self.credentials.configure(9111, index_key="rotated")
        self.assertIsNot(first, self.connector.get_client())
        self.assertEqual(self.connector.get_client().config.api_key, "rotated")

    def test_invalid_or_ambiguous_mappings_disable_every_client(self):
        path = self.credentials.path
        original = path.read_text()
        config = json.loads(original)
        second = {"alias": "dev-second-content", "index_key": "second", "alias_key": "second-alias"}
        cases = [
            original.replace("9111", "65536"),
            original.replace("9111", "9111/keys"),
            original.replace("127.0.0.1", "user@localhost"),
            original.replace("/plone", "/plone/"),
            original.replace("test-key", "bad\\nheader"),
            original.replace("test-key", ""),
            original.replace("dev-site-content", ".*"),
            original.replace("test-alias", "test-key"),
            original.replace('"sites":', '"sites": {}, "sites":'),
            original.replace("https://secondary.example.org", "bad"),
            original.replace("index_key", "api_key"),
            "null",
            "[",
            '{"index_key":"secret"}',
        ]
        for field in ("alias", "index_key", "alias_key"):
            config["sites"]["/Other"] = {**second, field: config["sites"]["/plone"][field]}
            cases.append(json.dumps(config))
        for number, text in enumerate(cases):
            with self.subTest(case=number):
                path.write_text(text)
                with self.assertRaises(TypesenseError) as caught:
                    self.connector.get_client()
                self.assertNotIn("secret", str(caught.exception))

    def test_no_fallback_to_a_development_file_when_systemd_is_configured(self):
        os.environ["PLONE_TYPESENSE_CREDENTIALS"] = str(self.credentials.path)
        os.environ["CREDENTIALS_DIRECTORY"] += "/absent"
        self.assertFalse(self.connector.configured)
        del os.environ["CREDENTIALS_DIRECTORY"]
        self.assertTrue(self.connector.configured)
        self.credentials.path.chmod(0o644)
        self.assertFalse(self.connector.configured)
