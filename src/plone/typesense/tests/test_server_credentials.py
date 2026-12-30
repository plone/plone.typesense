"""Server configuration is the only authority for a site's Typesense connection."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from Products.CMFPlone.factory import addPloneSite
from zope.component import getUtility
from zope.component.hooks import site

from plone import api
from plone.app.testing import SITE_OWNER_NAME, applyProfile
from plone.testing import zope
from plone.typesense import maintenance, setuphandlers
from plone.typesense.global_utilities.typesense import ITypesenseConnector, TypesenseError
from plone.typesense.interfaces import ITypesenseManager, ITypesenseSearchIndexQueueProcessor
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from plone.typesense.tests.fake_typesense import FakeTypesenseServer


class TestServerCredentials(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "typesense.json"
        self.enterContext(
            patch.dict(
                os.environ,
                CREDENTIALS_DIRECTORY=directory,
                TYPESENSE_API_KEY="legacy-global",
                TYPESENSE_HOST="other",
            )
        )
        os.environ.pop("PLONE_TYPESENSE_CREDENTIALS", None)
        self.connector = getUtility(ITypesenseConnector)
        self.manager = getUtility(ITypesenseManager)
        api.portal.set_registry_record("plone.typesense.typesense_controlpanel.enabled", True)

    def test_two_sites_share_a_worker_but_not_documents_or_aliases(self):
        first = self.layer["portal"]
        app = self.layer["app"]
        zope.login(app.acl_users, SITE_OWNER_NAME)
        self.addCleanup(zope.logout)
        addPloneSite(
            app, "News", setup_content=False, extension_ids=["plone.app.contenttypes:default"]
        )
        second = app.News
        server = FakeTypesenseServer().start()
        self.addCleanup(server.stop)
        self.path.write_text(
            json.dumps({
                "endpoint": f"http://127.0.0.1:{server.port}",
                "sites": {
                    "/plone": {
                        "alias": "dev-first-content",
                        "index_key": "first",
                        "alias_key": "one",
                    },
                    "/News": {
                        "alias": "dev-news-content",
                        "index_key": "second",
                        "alias_key": "two",
                    },
                },
            })
        )
        self.path.chmod(0o600)
        with site(second):
            applyProfile(second, "plone.typesense:default")
            setuphandlers.post_install(None)
            self.connector.index([{"id": "news", "Title": "Second"}])
            processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
            page = api.content.create(container=second, type="Document", id="news", title="News")
            processor.index(page)
        with site(first):
            setuphandlers.post_install(None)
            processor.send_changes()
            self.connector.index([{"id": "first", "Title": "First"}])
            self.assertNotIn(api.content.get_uuid(page), maintenance.typesense_uids())
            self.assertIn("first", maintenance.typesense_uids())
            self.connector.clear()
            self.assertEqual(maintenance.typesense_uids(), set())
            server.aliases["dev-first-content"] = "dev-first-content-3"
            server.aliases["dev-first-content-3"] = "dev-news-content-1"
            with self.assertRaises(TypesenseError):
                maintenance.typesense_uids()
            server.aliases["dev-first-content"] = "dev-news-content-1"
            with self.assertRaises(TypesenseError):
                self.connector.clear()
            with self.assertRaises(TypesenseError):
                maintenance.typesense_uids()
            setuphandlers.uninstall(None)
            self.assertEqual(server.aliases["dev-first-content"], "dev-news-content-1")
        with site(second):
            processor.send_changes()
            self.assertIn("news", maintenance.typesense_uids())
            self.assertIn(api.content.get_uuid(page), maintenance.typesense_uids())
            self.assertNotIn("first", maintenance.typesense_uids())
            applyProfile(second, "plone.typesense:uninstall")
            self.assertNotIn("dev-news-content", server.aliases)
            self.assertNotIn("dev-news-content-1", server.collections)
            self.assertIn("dev-first-content-2", server.collections)

    def test_unmapped_site_never_uses_legacy_settings_or_the_last_client(self):
        self.assertFalse(self.manager.active)
        self.path.write_text(
            json.dumps({
                "endpoint": "https://search.example.org:443",
                "sites": {
                    "/plone": {
                        "alias": "dev-first-content",
                        "index_key": "first",
                        "alias_key": "aliases",
                    }
                },
            })
        )
        self.path.chmod(0o600)
        self.assertTrue(self.manager.active)
        self.assertEqual(self.manager.collection_name, "dev-first-content")
        self.assertEqual(self.connector.get_client().config.nodes[0].host, "search.example.org")
        self.path.write_text(self.path.read_text().replace("/plone", "/other"))
        self.assertFalse(self.manager.active)
        with self.assertRaises(TypesenseError):
            self.connector.get_client()
