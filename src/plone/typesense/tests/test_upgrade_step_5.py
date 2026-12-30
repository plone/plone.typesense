"""Upgrade existing sites without importing or retaining their server credentials."""

import unittest

from plone.app.testing import TEST_USER_ID, setRoles
from plone.registry import Record, field
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from plone.typesense.utils import REGISTRY_PREFIX

PROFILE = "plone.typesense:default"


class TestUpgrade5(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        portal = self.layer["portal"]
        setRoles(portal, TEST_USER_ID, ["Manager"])
        self.setup = portal.portal_setup
        self.setup.setLastVersionForProfile(PROFILE, "4")
        self.registry = portal.portal_registry
        self.registry[f"{REGISTRY_PREFIX}.enabled"] = False
        self.registry[f"{REGISTRY_PREFIX}.bulk_size"] = 17
        self.registry[f"{REGISTRY_PREFIX}.ts_only_indexes"] = ["Title"]
        self.registry.records["other.api_key"] = Record(field.TextLine(), "unrelated")
        self.settings = self.typesense_settings()
        for name in (
            "host",
            "port",
            "protocol",
            "additional_nodes",
            "collection",
            "api_key",
            "search_api_key",
        ):
            self.registry.records[f"{REGISTRY_PREFIX}.{name}"] = Record(
                field.TextLine(), f"obsolete-{name}"
            )

    def typesense_settings(self):
        return {
            name: self.registry[name]
            for name in self.registry.records
            if name.startswith(f"{REGISTRY_PREFIX}.")
        }

    def test_upgrade_purges_only_the_obsolete_records(self):
        self.setup.upgradeProfile(PROFILE)
        self.assertEqual(("5",), self.setup.getLastVersionForProfile(PROFILE))
        self.assertEqual(self.settings, self.typesense_settings())
        self.assertEqual("unrelated", self.registry["other.api_key"])

    def test_upgrade_from_version_3_reaches_the_cleanup_step(self):
        self.setup.setLastVersionForProfile(PROFILE, "3")
        self.setup.upgradeProfile(PROFILE)
        self.assertEqual(("5",), self.setup.getLastVersionForProfile(PROFILE))
        self.assertEqual(self.settings, self.typesense_settings())

    def test_enabled_site_can_upgrade_offline_before_provisioning(self):
        self.setup.setLastVersionForProfile(PROFILE, "3")
        self.registry[f"{REGISTRY_PREFIX}.enabled"] = True
        self.setup.upgradeProfile(PROFILE)
        self.assertEqual(("5",), self.setup.getLastVersionForProfile(PROFILE))
        self.assertNotIn(f"{REGISTRY_PREFIX}.api_key", self.registry)
        self.assertTrue(self.registry[f"{REGISTRY_PREFIX}.enabled"])

    def test_profile_reimport_also_purges_old_records(self):
        del self.registry.records[f"{REGISTRY_PREFIX}.search_api_key"]
        self.setup.runAllImportStepsFromProfile(f"profile-{PROFILE}")
        self.assertEqual(self.settings, self.typesense_settings())

    def test_uninstall_without_upgrading_leaves_no_settings(self):
        self.setup.runAllImportStepsFromProfile("profile-plone.typesense:uninstall")
        self.assertEqual({}, self.typesense_settings())
