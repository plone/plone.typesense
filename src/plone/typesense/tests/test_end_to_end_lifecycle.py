"""End-to-end coverage of the content lifecycle beyond create/edit/delete.

``IndexProcessor`` is registered as an ``IIndexQueueProcessor`` utility, so
``Products.CMFCore.indexing`` hands it every catalog operation Plone performs.
These tests pin down that the operations Plone does *not* express as a plain
edit — rename, move, copy and workflow transitions — also reach Typesense
through that same queue, so no additional event subscriber is needed.
"""

from plone import api
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase


class TestLifecycleReachesTypesense(TypesenseEndToEndBase):
    """Every catalog-visible change must end up in Typesense."""

    def _create(self, id_, **kw):
        obj = api.content.create(
            container=self.portal, type="Document", id=id_, **kw
        )
        self.flush()
        return obj

    def test_renaming_content_reindexes_it(self):
        obj = self._create("oldname", title="Rename Me")
        uuid = api.content.get_uuid(obj)
        self.server.reset()

        api.content.rename(obj=obj, new_id="newname")
        self.flush()

        doc = self.server.document_by_id(uuid)
        self.assertIsNotNone(
            doc,
            "Renaming content sent nothing to Typesense; the stored document "
            "still points at the old path.",
        )
        self.assertTrue(
            doc.get("path.path", "").endswith("newname")
            or doc.get("plone_id") == "newname",
            f"The reindexed document does not reflect the new id: {doc!r}",
        )

    def test_moving_content_reindexes_it(self):
        target = api.content.create(
            container=self.portal, type="Folder", id="target-folder", title="Target"
        )
        obj = self._create("moveme", title="Move Me")
        uuid = api.content.get_uuid(obj)
        self.server.reset()

        api.content.move(source=obj, target=target)
        self.flush()

        self.assertIsNotNone(
            self.server.document_by_id(uuid),
            "Moving content sent nothing to Typesense.",
        )

    def test_copying_content_indexes_the_copy(self):
        obj = self._create("copyme", title="Copy Me")
        original_uuid = api.content.get_uuid(obj)
        self.server.reset()

        copy = api.content.copy(source=obj, target=self.portal, id="thecopy")
        self.flush()

        copy_uuid = api.content.get_uuid(copy)
        self.assertNotEqual(original_uuid, copy_uuid)
        self.assertIsNotNone(
            self.server.document_by_id(copy_uuid),
            "The copy was never indexed in Typesense.",
        )

    def test_workflow_transition_reindexes_review_state(self):
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(
            ("Document",), ("simple_publication_workflow",)
        )
        obj = self._create("publishme", title="Publish Me")
        uuid = api.content.get_uuid(obj)
        self.assertIsNotNone(
            self.server.document_by_id(uuid), "Precondition: not indexed."
        )

        api.content.transition(obj=obj, transition="publish")
        self.flush()

        doc = self.server.document_by_id(uuid)
        self.assertIsNotNone(
            doc, "A workflow transition sent nothing to Typesense."
        )
        self.assertEqual(
            "published",
            doc.get("review_state"),
            f"review_state was not updated in Typesense: {doc!r}",
        )

    def test_editing_indexes_the_document_exactly_once(self):
        """A second indexing path would write the same document twice."""
        obj = self._create("once", title="Once")
        self.server.reset()

        obj.title = "Twice"
        obj.reindexObject()
        self.flush()

        writes = [
            path
            for method, path, _body, _params in self.server.requests
            if method in ("POST", "PATCH")
            and path.rstrip("/").endswith(("/documents", "/documents/import"))
        ]
        self.assertEqual(
            1,
            len(writes),
            "A single edit produced more than one write to Typesense, which "
            f"means content is being indexed twice: {writes}",
        )
