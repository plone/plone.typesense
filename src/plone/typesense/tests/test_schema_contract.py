"""What a real Typesense server would accept, checked without one.

Typesense rejects a collection or a document that breaks its rules, with a 400
that is easy to lose in a log.  The fake server enforces those rules, and these
tests aim them at the schema plone.typesense actually ships and the documents
it actually produces.

Every case here was a live question in plans/NEXT-STEPS.md stage 6.
"""

import json
import unittest

from plone import api

from plone.typesense.controlpanels.typesense_controlpanel.controlpanel import (
    ITypesenseControlpanel,
)
from plone.typesense.mapping import MappingAdapter
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from plone.typesense.tests.fake_typesense import validate_document
from plone.typesense.tests.fake_typesense import validate_schema
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase


def default_schema():
    """The schema a new site creates its collection with."""
    custom = ITypesenseControlpanel["ts_schema"].default
    mapping = MappingAdapter(api.portal.get_tool("portal_catalog"))
    return json.loads(json.dumps(mapping.get_schema("content-1", custom)))


class TestShippedSchemaIsValid(unittest.TestCase):
    """The default ts_schema has to survive collections.create()."""

    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def test_default_schema_is_accepted(self):
        self.assertIsNone(validate_schema(default_schema()))

    def test_default_sorting_field_is_not_a_string_field(self):
        """It was `sortable_title`, which Typesense refuses."""
        schema = default_schema()
        sorting_field = schema.get("default_sorting_field")
        if sorting_field is None:
            return
        declared = {f["name"]: f for f in schema["fields"]}[sorting_field]
        self.assertIn(declared["type"], ("int32", "int64", "float"))

    def test_every_field_declares_a_type(self):
        for field in default_schema()["fields"]:
            self.assertIn("type", field, f"{field} has no type")

    def test_a_string_default_sorting_field_is_rejected(self):
        """Guards the validator itself: it has to catch the old mistake."""
        schema = default_schema()
        schema["default_sorting_field"] = "sortable_title"
        self.assertIsNotNone(validate_schema(schema))


class TestDocumentsMatchTheSchema(TypesenseEndToEndBase):
    """The documents Plone produces have to satisfy the shipped schema."""

    def _documents(self):
        self.flush()
        return self.server.all_documents()

    def _assert_all_valid(self, documents):
        schema = default_schema()
        self.assertTrue(documents, "Nothing was indexed.")
        for doc in documents:
            problem = validate_document(schema, doc)
            self.assertIsNone(
                problem, f"Typesense would reject this document: {problem}"
            )

    def test_a_document_matches_the_schema(self):
        api.content.create(
            container=self.portal, type="Document", id="doc", title="Doc"
        )
        self._assert_all_valid(self._documents())

    def test_the_site_root_matches_the_schema(self):
        """The portal has no position in a parent and no workflow state."""
        api.content.create(
            container=self.portal, type="Document", id="trigger", title="Trigger"
        )
        docs = self._documents()
        root = [d for d in docs if d.get("path") == "/plone"]
        self.assertTrue(root, "The site root was never indexed.")
        self._assert_all_valid(root)

    def test_a_file_matches_the_schema(self):
        from plone.namedfile.file import NamedBlobFile

        api.content.create(
            container=self.portal,
            type="File",
            id="a-file",
            title="A File",
            file=NamedBlobFile(
                data=b"hello", filename="a.txt", contentType="text/plain"
            ),
        )
        self._assert_all_valid(self._documents())

    def test_get_obj_position_in_parent_is_an_integer(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="positioned", title="P"
        )
        uuid = api.content.get_uuid(obj)
        self.flush()
        doc = self.server.document_by_id(uuid)
        self.assertIsInstance(
            doc.get("getObjPositionInParent"),
            int,
            "getObjPositionInParent used to be declared as a string while an "
            "integer was sent.",
        )

    def test_no_document_contains_a_nested_object(self):
        """The collection does not enable nested fields."""
        api.content.create(
            container=self.portal, type="Document", id="nested", title="Nested"
        )
        for doc in self._documents():
            for name, value in doc.items():
                self.assertNotIsInstance(
                    value,
                    dict,
                    f"`{name}` is a nested object, which needs "
                    "enable_nested_fields.",
                )

    def test_effective_range_is_two_flat_integers(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="ranged", title="Ranged"
        )
        uuid = api.content.get_uuid(obj)
        self.flush()
        doc = self.server.document_by_id(uuid)
        self.assertIsInstance(doc.get("effectiveRange1"), int)
        self.assertIsInstance(doc.get("effectiveRange2"), int)
        self.assertNotIn("effectiveRange", doc)

    def test_generated_schema_interfaces_are_not_shipped(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="provides", title="Provides"
        )
        uuid = api.content.get_uuid(obj)
        self.flush()
        provides = self.server.document_by_id(uuid).get("object_provides", [])
        self.assertTrue(provides, "object_provides was not indexed at all.")
        self.assertFalse(
            [p for p in provides if p.startswith("plone.dexterity.schema.generated.")],
            "Per-site generated schema interfaces are still shipped in every "
            "document; nothing can query them.",
        )
        self.assertIn(
            "plone.app.contenttypes.interfaces.IDocument",
            provides,
            "Trimming object_provides must not drop the interfaces that are "
            "actually queried.",
        )


class TestBulkImport(TypesenseEndToEndBase):
    """index() sends one request per batch, not one per document."""

    def test_indexing_uses_the_import_endpoint(self):
        for i in range(3):
            api.content.create(
                container=self.portal, type="Document", id=f"bulk-{i}", title=f"B{i}"
            )
        self.flush()

        imports = [
            path
            for method, path, _body, _params in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]
        singles = [
            path
            for method, path, _body, _params in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents")
        ]
        self.assertTrue(imports, "index() did not use the bulk import endpoint.")
        self.assertFalse(
            singles,
            "index() still upserts one document per HTTP request.",
        )

    def test_a_whole_batch_is_sent_in_one_request(self):
        for i in range(4):
            api.content.create(
                container=self.portal, type="Document", id=f"batch-{i}", title=f"B{i}"
            )
        self.flush()

        bodies = [
            body
            for method, path, body, _params in self.server.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]
        self.assertEqual(
            1, len(bodies), "The batch was split across several requests."
        )
        # The fake parses JSONL bodies back to the raw string.
        lines = [line for line in str(bodies[0]).split("\n") if line.strip()]
        self.assertGreaterEqual(len(lines), 4)

    def test_all_documents_from_a_batch_are_stored(self):
        for i in range(4):
            api.content.create(
                container=self.portal, type="Document", id=f"stored-{i}", title=f"S{i}"
            )
        self.flush()
        titles = [d.get("Title") for d in self.server.all_documents()]
        for i in range(4):
            self.assertIn(f"S{i}", titles)


class TestConnectionErrorsAreReported(TypesenseEndToEndBase):
    """test_connection() has to say what is wrong, not raise AttributeError."""

    def test_a_bad_api_key_is_reported_as_a_typesense_error(self):
        from plone.typesense.global_utilities.typesense import TypesenseError

        api.portal.set_registry_record(
            "plone.typesense.typesense_controlpanel.port", "1"
        )
        self.connector.data.client = None

        with self.assertRaises(TypesenseError):
            self.connector.test_connection()

    def test_typesense_error_is_catchable_as_an_exception(self):
        from plone.typesense.global_utilities.typesense import TypesenseError

        self.assertTrue(issubclass(TypesenseError, Exception))
        try:
            raise TypesenseError("boom")
        except Exception:
            pass
        else:  # pragma: no cover
            self.fail("TypesenseError is not catchable as an Exception")
