"""Server configuration is the only authority for a site's Typesense connection."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import transaction
from Products.CMFPlone.factory import addPloneSite
from zope.component import getUtility
from zope.component.hooks import site

from plone import api
from plone.app.testing import SITE_OWNER_NAME, applyProfile
from plone.testing import zope
from plone.typesense import maintenance, setuphandlers
from plone.typesense.global_utilities.typesense import ITypesenseConnector, TypesenseError
from plone.typesense.interfaces import ITypesenseManager, ITypesenseSearchIndexQueueProcessor
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.tests.fake_typesense import FakeTypesenseServer


class TestServerCredentials(unittest.TestCase):
    layer = PLONE_TYPESENSE_FUNCTIONAL_TESTING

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

    def two_sites(self):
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
        return first, second, server

    def test_mixed_commit_indexes_each_document_in_its_own_collection(self):
        first, second, server = self.two_sites()
        with site(first):
            first.reindexObject()
            api.content.create(container=first, type="Document", id="one", title="One")
        with site(second):
            api.content.create(container=second, type="Document", id="two", title="Two")
        with site(first):
            transaction.commit()
        with site(first):
            first.one.title = "First edit"
            first.one.reindexObject()
        with site(second):
            second.two.title = "Second edit"
            second.two.reindexObject()
        with site(first):
            transaction.commit()
        for alias, wanted, forbidden in (
            ("dev-first-content", "First edit", "Second edit"),
            ("dev-news-content", "Second edit", "First edit"),
        ):
            docs = server.documents[server.resolve(alias)]
            titles = {doc.get("Title") for doc in docs.values()}
            self.assertIn(wanted, titles)
            self.assertNotIn(forbidden, titles)
        self.assertNotIn("/News/two", first.portal_catalog._catalog.uids)
        self.assertNotIn("/plone/one", second.portal_catalog._catalog.uids)
        with site(second):
            second.two.unindexObject()
        with site(first):
            transaction.commit()
        self.assertNotIn("/News/two", second.portal_catalog._catalog.uids)
        self.assertNotIn(
            api.content.get_uuid(second.two), server.documents[server.resolve("dev-news-content")]
        )
        self.assertIn(
            api.content.get_uuid(first.one), server.documents[server.resolve("dev-first-content")]
        )

    def test_lazy_results_cannot_fetch_pages_from_another_site(self):
        first, second, server = self.two_sites()
        with site(first):
            api.portal.set_registry_record("plone.typesense.typesense_controlpanel.bulk_size", 1)
            for title in ("one", "two"):
                api.content.create(container=first, type="Document", id=title, title=title)
            results = self.manager.search({"portal_type": "Document"})
            self.assertEqual(len(results), 2)
        with site(second):
            before = len(server.requests)
            with self.assertRaises(TypesenseError):
                results[1]
            self.assertEqual(len(server.requests), before)
        with site(first):
            self.assertIn(results[1].Title, ("one", "two"))

    def test_two_sites_share_a_worker_but_not_documents_or_aliases(self):
        first, second, server = self.two_sites()
        with site(second):
            setuphandlers.post_install(None)
            self.connector.index([{"id": "news", "Title": "Second"}])
            processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
            page = api.content.create(container=second, type="Document", id="news", title="News")
            processor.index(page)
        with site(first):
            setuphandlers.post_install(None)
            processor.index(page)
            processor.send_changes()
            self.assertIsNone(processor.get_object("/News/news"))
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
