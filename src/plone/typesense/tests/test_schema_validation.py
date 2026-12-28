"""Tests for Typesense schema validation."""

import json
import unittest

from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING


class TestDefaultSchemaFields(unittest.TestCase):
    """Verify that the default ts_schema shipped with the control panel is valid."""

    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        from plone import api

        self.portal = self.layer["portal"]
        self.schema = api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.ts_schema"
        )

    def test_all_fields_have_name(self):
        for field in self.schema["fields"]:
            self.assertIn("name", field, f"Field missing 'name': {field}")

    def test_all_fields_have_type(self):
        for field in self.schema["fields"]:
            self.assertIn(
                "type",
                field,
                f"Field '{field.get('name', '?')}' is missing required 'type' key",
            )
