"""End-to-end indexing tests against a Typesense-protocol fake server.

These tests drive the real Plone content lifecycle (create / edit / delete)
and assert on what ``plone.typesense`` actually sends to Typesense over
HTTP.  They cover the three questions that decide whether the integration
is production ready:

1. Does creating content in Plone put a document into Typesense?
2. Can expensive catalog indexes (``SearchableText``) be dropped from
   ``portal_catalog`` while Typesense keeps serving full text?
3. Does binary content (PDF / office documents) reach Typesense as text?
"""

import json
import unittest

import transaction
from plone import api
from plone.app.testing import TEST_USER_ID
from plone.app.testing import setRoles
from zope.component import getUtility

from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.tests.fake_typesense import FakeTypesenseServer


PREFIX = "plone.typesense.typesense_controlpanel"

def _minimal_pdf(text):
    """Build the smallest single-page PDF carrying ``text``.

    Written out with a real cross-reference table and %%EOF marker: lenient
    tools like ``pdftotext`` will read a truncated PDF, but a strict parser
    such as pypdf will not, and both have to be able to read this one.
    """
    stream = b"BT /F1 18 Tf 20 100 Td (" + text + b") Tj ET\n"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length "
        + str(len(stream)).encode()
        + b">>stream\n"
        + stream
        + b"endstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref_at = len(out)
    size = str(len(objects) + 1).encode()
    out += b"xref\n0 " + size + b"\n0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += b"trailer\n<</Size " + size + b"/Root 1 0 R>>\n"
    out += b"startxref\n" + str(xref_at).encode() + b"\n%%EOF\n"
    return bytes(out)


#: A single page PDF containing the word "Hovercraft".
MINIMAL_PDF = _minimal_pdf(b"Hovercraft full of eels")


class TypesenseEndToEndBase(unittest.TestCase):
    """Wire a live Plone site to an in-process Typesense fake."""

    layer = PLONE_TYPESENSE_FUNCTIONAL_TESTING

    @classmethod
    def setUpClass(cls):
        cls.server = FakeTypesenseServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.portal = self.layer["portal"]
        self.request = self.layer["request"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        self.server.reset()

        api.portal.set_registry_record(f"{PREFIX}.host", "127.0.0.1")
        api.portal.set_registry_record(f"{PREFIX}.port", str(self.server.port))
        api.portal.set_registry_record(f"{PREFIX}.protocol", "http")
        api.portal.set_registry_record(f"{PREFIX}.api_key", self.server.api_key)
        api.portal.set_registry_record(f"{PREFIX}.collection", "content")
        api.portal.set_registry_record(f"{PREFIX}.enabled", True)

        # The connector caches its client per thread; drop it so the new
        # host/port from the registry are picked up.
        self.connector = getUtility(ITypesenseConnector)
        self.connector.data.client = None

    def tearDown(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        self.connector.data.client = None
        transaction.abort()

    def flush(self):
        """Commit so the CMFCore indexing queue is processed."""
        transaction.commit()


class TestContentIsIndexed(TypesenseEndToEndBase):
    """Creating content in Plone should create a Typesense document."""

    def test_creating_a_document_sends_it_to_typesense(self):
        api.content.create(
            container=self.portal,
            type="Document",
            id="hovercraft",
            title="My Hovercraft",
            description="It is full of eels",
        )
        self.flush()

        docs = self.server.all_documents()
        self.assertTrue(
            docs,
            "No document reached Typesense after creating Plone content. "
            f"Requests seen: {self.server.requests}",
        )
        titles = [d.get("Title") for d in docs]
        self.assertIn("My Hovercraft", titles)

    def test_indexed_document_is_keyed_by_plone_uuid(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="uid-check", title="UID Check"
        )
        expected_uuid = api.content.get_uuid(obj)
        self.flush()

        doc = self.server.document_by_id(expected_uuid)
        self.assertIsNotNone(
            doc,
            f"No Typesense document stored under the Plone UUID {expected_uuid}. "
            f"Stored ids: {[d.get('id') for d in self.server.all_documents()]}",
        )

    def test_editing_content_updates_the_typesense_document(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="editme", title="Before"
        )
        self.flush()
        self.server.reset()

        obj.title = "After"
        obj.reindexObject()
        self.flush()

        docs = self.server.all_documents()
        self.assertTrue(docs, "Editing content sent nothing to Typesense.")
        self.assertIn("After", [d.get("Title") for d in docs])

    def test_deleting_content_removes_the_typesense_document(self):
        obj = api.content.create(
            container=self.portal, type="Document", id="deleteme", title="Delete Me"
        )
        uuid = api.content.get_uuid(obj)
        self.flush()
        self.assertIsNotNone(
            self.server.document_by_id(uuid), "Precondition: document was not indexed."
        )

        api.content.delete(obj=obj, check_linkintegrity=False)
        self.flush()

        self.assertIsNone(
            self.server.document_by_id(uuid),
            "Deleting Plone content left an orphaned document in Typesense. "
            f"Requests seen: {[(m, p) for m, p, _b, _q in self.server.requests]}",
        )


class TestSearchableTextIndexRemoval(TypesenseEndToEndBase):
    """Dropping SearchableText from portal_catalog must not lose full text.

    The point of the integration is to make Plone cheaper: the expensive
    ZCTextIndex lives in Typesense, not in the ZODB catalog.
    """

    def _drop_index(self, name):
        catalog = api.portal.get_tool("portal_catalog")
        if name in catalog.indexes():
            catalog.delIndex(name)

    def test_searchable_text_can_be_removed_from_catalog(self):
        self._drop_index("SearchableText")
        catalog = api.portal.get_tool("portal_catalog")
        self.assertNotIn("SearchableText", catalog.indexes())

    def test_content_still_indexes_after_dropping_searchable_text(self):
        self._drop_index("SearchableText")

        api.content.create(
            container=self.portal,
            type="Document",
            id="no-st-index",
            title="Still Indexed",
            description="Body text lives in Typesense now",
        )
        self.flush()

        docs = self.server.all_documents()
        self.assertTrue(
            docs,
            "After removing the SearchableText catalog index, creating content "
            "sent nothing to Typesense.",
        )

    def test_searchable_text_still_reaches_typesense_without_catalog_index(self):
        """This is the whole value proposition of the integration."""
        self._drop_index("SearchableText")

        api.content.create(
            container=self.portal,
            type="Document",
            id="fulltext",
            title="Fulltext Doc",
            description="A unique phrase: xylophone marmalade",
        )
        self.flush()

        docs = self.server.all_documents()
        self.assertTrue(docs, "Nothing indexed at all.")
        combined = json.dumps(docs)
        self.assertIn(
            "SearchableText",
            combined,
            "SearchableText was dropped from portal_catalog and then never sent "
            "to Typesense, so the full text is now stored nowhere.",
        )
        self.assertIn(
            "xylophone marmalade",
            combined,
            "The document body never reached Typesense after the catalog index "
            "was removed.",
        )


class TestSearchRouting(TypesenseEndToEndBase):
    """Searching Plone should actually query Typesense.

    Indexing into Typesense is only half the integration; if
    ``portal_catalog`` never asks Typesense anything, the collection is
    write-only.
    """

    def test_catalog_search_queries_typesense(self):
        api.content.create(
            container=self.portal,
            type="Document",
            id="findme",
            title="Findme Aardvark",
        )
        self.flush()
        before = len(self.server.paths_for("GET"))

        catalog = api.portal.get_tool("portal_catalog")
        catalog.searchResults(SearchableText="Aardvark")

        searched = [
            path
            for path in self.server.paths_for("GET")
            if path.endswith("/documents/search")
        ]
        self.assertTrue(
            searched,
            "portal_catalog.searchResults() never issued a search request to "
            "Typesense; the collection is write-only. "
            f"(GET requests before={before}, all paths={self.server.paths_for('GET')})",
        )

    def test_catalog_tool_search_methods_are_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(
            hasattr(catalog, "_old_searchResults"),
            "CatalogTool.searchResults is not patched, so searches can never be "
            "routed to Typesense. patches/configure.zcml is never included from "
            "the package's main configure.zcml.",
        )


class TestTypesenseOnlyIndexes(TypesenseEndToEndBase):
    """``ts_only_indexes`` is the switch that makes the whole design work.

    It names the indexes that live in Typesense but *not* in
    ``portal_catalog``.  Two things depend on it: the indexer must still
    collect those values, and the search path must recognise a query as
    belonging to Typesense.
    """

    def test_ts_only_indexes_is_populated(self):
        from plone.typesense.utils import get_ts_only_indexes

        self.assertTrue(
            get_ts_only_indexes(),
            "ts_only_indexes resolves to an empty set, so no index can ever be "
            "Typesense-only: dropping a catalog index silently drops the data, "
            "and search never routes to Typesense.",
        )

    def test_ts_only_indexes_contains_searchable_text_by_default(self):
        from plone.typesense.utils import get_ts_only_indexes

        self.assertIn("SearchableText", get_ts_only_indexes())


class TestBinaryContentExtraction(TypesenseEndToEndBase):
    """PDF and office documents should be searchable by their text.

    Plone extracts blob text itself, in
    ``plone.app.contenttypes.indexers.SearchableText_file``, via
    ``portal_transforms``.  So the integration gets binary content for free
    *provided* a transform path to ``text/plain`` exists for that MIME type.
    Where no transform exists, ``plone.typesense`` needs its own fallback --
    ``blob_extraction.py`` was written for exactly this but is never called.
    """

    def _make_file(self, obj_id, filename, data, content_type):
        from plone.namedfile.file import NamedBlobFile

        return api.content.create(
            container=self.portal,
            type="File",
            id=obj_id,
            title=filename,
            file=NamedBlobFile(data=data, filename=filename, contentType=content_type),
        )

    def _has_transform(self, mimetype):
        transforms = api.portal.get_tool("portal_transforms")
        return transforms._findPath(mimetype, "text/plain") is not None

    def _can_extract(self, mimetype):
        """Either Plone can transform the type, or our fallback can read it."""
        if self._has_transform(mimetype):
            return True
        from plone.typesense import blob_extraction

        if mimetype == "application/pdf":
            return blob_extraction.HAS_PYPDF
        if mimetype.endswith("wordprocessingml.document"):
            return blob_extraction.HAS_DOCX
        return False

    def test_uploaded_file_is_indexed_at_all(self):
        self._make_file("report.pdf", "report.pdf", MINIMAL_PDF, "application/pdf")
        self.flush()

        docs = self.server.all_documents()
        self.assertTrue(docs, "Uploading a file sent nothing to Typesense.")

    def test_plain_text_file_content_reaches_typesense(self):
        """The delegation path itself works when a transform is available."""
        self._make_file(
            "notes.txt",
            "notes.txt",
            b"pining for the fjords",
            "text/plain",
        )
        self.flush()

        combined = json.dumps(self.server.all_documents())
        self.assertIn(
            "pining for the fjords",
            combined,
            "Even plain text file content does not reach Typesense.",
        )

    def test_pdf_text_content_reaches_typesense(self):
        if not self._can_extract("application/pdf"):
            self.skipTest(
                "No portal_transforms path for application/pdf (needs pdftotext "
                "from poppler-utils) and pypdf is not installed either "
                "(pip install 'plone.typesense[blobs]')."
            )
        self._make_file("eels.pdf", "eels.pdf", MINIMAL_PDF, "application/pdf")
        self.flush()

        combined = json.dumps(self.server.all_documents())
        self.assertIn(
            "Hovercraft",
            combined,
            "The text inside the uploaded PDF never reached Typesense, so the "
            "file cannot be found by its content.",
        )

    def test_docx_text_content_reaches_typesense(self):
        docx_mimetype = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        if not self._can_extract(docx_mimetype):
            self.skipTest(
                "No portal_transforms path for .docx (needs an office document "
                "converter) and python-docx is not installed either "
                "(pip install 'plone.typesense[blobs]')."
            )
        self._make_file(
            "memo.docx", "memo.docx", _minimal_docx(b"Spanish Inquisition"), docx_mimetype
        )
        self.flush()

        combined = json.dumps(self.server.all_documents())
        self.assertIn(
            "Spanish Inquisition",
            combined,
            "The text inside the uploaded DOCX never reached Typesense.",
        )


def _minimal_docx(text):
    """Build the smallest valid .docx carrying a single paragraph."""
    import io
    import zipfile

    document_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/'
        b'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
        + text
        + b"</w:t></w:r></w:p></w:body></w:document>"
    )
    content_types = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        b'content-types"><Default Extension="xml" ContentType="application/xml"/>'
        b'<Override PartName="/word/document.xml" ContentType="application/'
        b'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        b"</Types>"
    )
    rels = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
        b'relationships"><Relationship Id="rId1" Type="http://schemas.'
        b'openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        b'Target="word/document.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()
