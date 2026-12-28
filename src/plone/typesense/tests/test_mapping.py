"""The schema of the collection comes from the catalog indexes."""

from plone import api
from plone.typesense.interfaces import IMappingAdapter
from plone.typesense.interfaces import IMappingProvider
from plone.typesense.mapping import detect_schema_changes
from plone.typesense.mapping import MappingAdapter
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from plone.typesense.tests.fake_typesense import validate_schema
from zope.component import getGlobalSiteManager
from zope.interface import Interface

import unittest


class ExtraFields:
    def __init__(self, catalog):
        pass

    def get_fields(self):
        return [{"name": "location", "type": "geopoint"}, {"name": "Title", "type": "int32"}]


class TestMapping(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.catalog = api.portal.get_tool("portal_catalog")
        self.mapping = MappingAdapter(self.catalog)

    def fields(self, custom=None):
        schema = self.mapping.get_schema("content", custom)
        return {field["name"]: field for field in schema["fields"]}

    def test_interface(self):
        self.assertTrue(IMappingAdapter.providedBy(self.mapping))

    def test_typesense_accepts_the_schema(self):
        self.assertIsNone(validate_schema(self.mapping.get_schema("content")))

    def test_every_index_has_fields(self):
        fields = self.fields()
        for name in ("exact_portal_type", "exact_allowedRolesAndUsers", "path_parents"):
            self.assertEqual("int64[]", fields[name]["type"])
        self.assertEqual("string", fields["Title"]["type"])
        self.assertEqual("string[]", fields["SearchableText"]["type"])
        self.assertEqual("int64[]", fields["start"]["type"])
        self.assertTrue(fields["sort_sortable_title"]["sort"])
        self.assertIn("effectiveRange1", fields)
        self.assertIn("effectiveRange2", fields)

    def test_no_field_is_required(self):
        self.assertEqual([], [f["name"] for f in self.fields().values() if not f["optional"]])

    def test_words_are_separated_like_in_plone(self):
        separators = self.mapping.get_schema("content")["token_separators"]
        self.assertLessEqual({"-", ".", "/", "@", "'"}, set(separators))
        self.assertNotIn("_", separators)

    def test_a_custom_facet(self):
        custom = {"fields": [{"name": "Subject", "type": "string[]", "facet": True}]}
        expected = {"name": "Subject", "type": "string[]", "facet": True, "optional": True}
        self.assertEqual(expected, self.fields(custom)["Subject"])

    def test_a_custom_option_of_a_text(self):
        custom = {"fields": [{"name": "Title", "type": "string", "stem": True}]}
        self.assertTrue(self.fields(custom)["Title"]["stem"])

    def test_a_custom_schema_cannot_break_the_filters(self):
        custom = {"fields": [{"name": "path_parents", "type": "string[]"}]}
        self.assertEqual("int64[]", self.fields(custom)["path_parents"]["type"])

    def test_a_custom_schema_cannot_list_who_may_see_an_item(self):
        names = ("allowedRolesAndUsers", "exact_allowedRolesAndUsers")
        custom = {"fields": [{"name": name, "type": "string[]", "facet": True} for name in names]}
        for name in names:
            self.assertEqual(self.fields()[name], self.fields(custom)[name])
            self.assertNotIn("facet", self.fields(custom)[name])

    def test_a_custom_field_without_a_type(self):
        self.assertEqual("auto", self.fields({"fields": [{"name": "extra"}]})["extra"]["type"])

    def test_a_provider_adds_fields_but_does_not_replace_them(self):
        site_manager = getGlobalSiteManager()
        arguments = (ExtraFields, (Interface,), IMappingProvider, "extra")
        site_manager.registerAdapter(*arguments)
        self.addCleanup(site_manager.unregisterAdapter, *arguments)
        fields = self.fields()
        self.assertEqual("geopoint", fields["location"]["type"])
        self.assertEqual("string", fields["Title"]["type"])


class TestDetectSchemaChanges(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.catalog = api.portal.get_tool("portal_catalog")
        self.schema = MappingAdapter(self.catalog).get_schema("content")

    def test_no_changes(self):
        changes = detect_schema_changes(self.catalog, self.schema)
        self.assertEqual({"added": [], "removed": [], "type_changed": []}, changes)

    def test_changes(self):
        fields = [field for field in self.schema["fields"] if field["name"] != "Title"]
        fields = [{**f, "type": "string"} if f["name"] == "path_depth" else f for f in fields]
        fields += [{"name": ".*", "type": "auto"}, {"name": "old", "type": "string"}]
        changes = detect_schema_changes(self.catalog, {"fields": fields})
        self.assertEqual(["Title"], [field["name"] for field in changes["added"]])
        self.assertEqual(["old"], [field["name"] for field in changes["removed"]])
        changed = {"name": "path_depth", "catalog_type": "int32", "typesense_type": "string"}
        self.assertEqual([changed], changes["type_changed"])
