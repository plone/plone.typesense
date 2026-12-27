"""Tests for upgrade step 3 -> 4."""

from plone import api
from plone.typesense.catalogindex import replaced_indexes
from plone.typesense.tests.test_end_to_end_indexing import PREFIX
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase


class TestUpgrade4(TypesenseEndToEndBase):
    def setUp(self):
        super().setUp()
        self.catalog = api.portal.get_tool("portal_catalog")
        self.setup = api.portal.get_tool("portal_setup")
        self.setup.setLastVersionForProfile("plone.typesense:default", "3")
        api.content.create(self.portal, "Document", "bagel", title="Bagel")
        self.flush()

    def upgrade(self):
        self.setup.upgradeProfile("plone.typesense:default")
        self.assertEqual(
            ("4",), self.setup.getLastVersionForProfile("plone.typesense:default")
        )

    def test_a_site_that_deleted_its_text_indexes(self):
        names = {"Title", "Description", "SearchableText"}
        self.catalog.manage_delIndex(sorted(names))
        self.server.reset()
        self.upgrade()
        self.assertEqual(names, replaced_indexes(self.catalog))
        self.assertIn("SearchableText", self.catalog.indexes())
        found = api.content.find(SearchableText="bagel")
        self.assertEqual(["bagel"], [brain.getId for brain in found])

    def test_a_site_that_kept_them(self):
        self.upgrade()
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertEqual(1, len(self.catalog(Title="bagel")))

    def test_settings_stay(self):
        api.portal.set_registry_record(f"{PREFIX}.bulk_size", 17)
        self.upgrade()
        self.assertEqual(17, api.portal.get_registry_record(f"{PREFIX}.bulk_size"))

    def test_a_site_without_typesense(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        before = len(self.server.requests)
        self.upgrade()
        self.assertEqual(before, len(self.server.requests))

    def test_a_site_that_deleted_its_text_indexes_and_switched_typesense_off(self):
        self.catalog.manage_delIndex(["Title", "Description", "SearchableText"])
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        self.upgrade()
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertEqual(1, len(self.catalog(SearchableText="bagel")))
