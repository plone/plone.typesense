"""Tests for Phase 1: Catalog Lifecycle — Keep Typesense in sync."""

import inspect
import unittest
from unittest.mock import MagicMock, patch, PropertyMock

from plone.typesense.interfaces import IndexingActions


def _make_actions():
    """Create a fresh IndexingActions instance."""
    return IndexingActions(
        index={},
        reindex={},
        unindex={},
        index_blobs={},
        uuid_path={},
    )


class TestEventSubscriberObjectModified(unittest.TestCase):
    """Test object_modified subscriber."""

class TestEventSubscriberObjectMoved(unittest.TestCase):
    """Test object_moved subscriber."""

class TestUncatalogObjectPatch(unittest.TestCase):
    """Test uncatalog_object patch queues Typesense delete."""

    def test_source_extracts_uid_before_original(self):
        """Verify UUID is extracted before calling the original method."""
        from plone.typesense.patches import uncatalog_object

        source = inspect.getsource(uncatalog_object)
        # UUID extraction should come before _old_uncatalog_object call
        uid_extraction_pos = source.find("getMetadataForRID")
        original_call_pos = source.find("_old_uncatalog_object")
        self.assertGreater(original_call_pos, uid_extraction_pos)

    def test_source_queues_delete(self):
        from plone.typesense.patches import uncatalog_object

        source = inspect.getsource(uncatalog_object)
        self.assertIn("actions.unindex", source)

class TestReindexViewPermission(unittest.TestCase):
    """Test reindex view requires ManagePortal permission."""

    def test_zcml_permission(self):
        """Verify the ZCML registers with cmf.ManagePortal permission."""
        with open(
            "src/plone/typesense/views/configure.zcml", "r"
        ) as f:
            zcml_content = f.read()

        # Find the reindex-collection registration
        import re
        # Match the browser:page block for typesense-reindex-collection
        pattern = r'name="typesense-reindex-collection".*?permission="([^"]+)"'
        match = re.search(pattern, zcml_content, re.DOTALL)
        self.assertIsNotNone(match, "Could not find reindex-collection page registration")
        self.assertEqual(match.group(1), "cmf.ManagePortal")


class TestPatchesZCML(unittest.TestCase):
    """Test patches ZCML registration."""

    def test_all_patches_registered(self):
        with open(
            "src/plone/typesense/patches/configure.zcml", "r"
        ) as f:
            zcml_content = f.read()

        self.assertIn("uncatalog_object", zcml_content)
        self.assertIn("manage_catalogRebuild", zcml_content)
        self.assertIn("manage_catalogClear", zcml_content)

    def test_patches_preserve_original(self):
        with open(
            "src/plone/typesense/patches/configure.zcml", "r"
        ) as f:
            zcml_content = f.read()

        # All patches should preserve the original method
        self.assertEqual(zcml_content.count('preserveOriginal="True"'), 7)


if __name__ == "__main__":
    unittest.main()
