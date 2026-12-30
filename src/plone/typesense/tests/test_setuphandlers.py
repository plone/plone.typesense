"""Profile hooks never guess which collection to create or remove."""

import unittest
from unittest.mock import patch

from plone import api
from plone.typesense import setuphandlers
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.tests.test_end_to_end_indexing import PREFIX, TypesenseEndToEndBase


class TestProfileHooks(TypesenseEndToEndBase):
    def test_install_is_repeatable_and_uninstall_removes_only_the_current_target(self):
        setuphandlers.post_install(None)
        setuphandlers.post_install(None)
        self.assertEqual(self.server.aliases, {"dev-site-content": "dev-site-content-1"})
        self.server.collections["other"] = {"name": "other"}
        setuphandlers.uninstall(None)
        self.assertFalse(self.server.aliases)
        self.assertEqual(list(self.server.collections), ["other"])

    def test_missing_mapping_skips_both_hooks(self):
        self.credentials.path.unlink()
        setuphandlers.post_install(None)
        setuphandlers.uninstall(None)
        self.assertFalse(self.server.requests)

    def test_disabled_site_skips_initialization(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        setuphandlers.post_install(None)
        self.assertFalse(self.server.requests)

    def test_uninstall_does_not_fall_back_to_a_bare_collection(self):
        self.server.collections["dev-site-content"] = {"name": "dev-site-content"}
        setuphandlers.uninstall(None)
        self.assertIn("dev-site-content", self.server.collections)

    def test_numbered_alias_cannot_redirect_a_delete(self):
        self.server.collections["other"] = {"name": "other"}
        self.server.aliases["dev-site-content-1"] = "other"
        with self.assertRaises(TypesenseError):
            self.connector.clear()
        self.assertIn("other", self.server.collections)

    def test_site_schema_cannot_link_another_collection_or_remote_model(self):
        for option in ({"reference": "other.id"}, {"embed": {"from": ["Title"]}}):
            schema = {"fields": [{"name": "custom", "type": "string", **option}]}
            api.portal.set_registry_record(f"{PREFIX}.ts_schema", schema)
            with self.assertRaises(TypesenseError):
                self.connector.clear()
        self.assertFalse(self.server.collections)

    def test_foreign_or_invalid_targets_are_never_used(self):
        for target in (
            "dev-site-content-0",
            "dev-site-content-01",
            "dev-site-content-1/more",
            "other-1",
            "dev-site-content-1-other-2",
            "dev-site-content",
        ):
            with self.subTest(target=target):
                for operation in (
                    self.connector.use_collection,
                    lambda name: self.connector.index([{"id": "a"}], name),
                    lambda name: self.connector.delete(["a"], name),
                ):
                    with self.assertRaises(TypesenseError):
                        operation(target)
        self.assertFalse(self.server.aliases)

    def test_without_connector_the_catalog_still_gets_its_indexes_back(self):
        with (
            patch.object(setuphandlers, "_get_connector", return_value=None),
            patch.object(setuphandlers, "restore_indexes") as restore,
        ):
            setuphandlers.post_install(None)
            setuphandlers.uninstall(None)
        restore.assert_called_once_with()


class TestHiddenProfiles(unittest.TestCase):
    def test_hidden_profiles(self):
        profiles = setuphandlers.HiddenProfiles()
        self.assertIn("plone.typesense:uninstall", profiles.getNonInstallableProfiles())
        self.assertIn("plone.typesense.upgrades", profiles.getNonInstallableProducts())
