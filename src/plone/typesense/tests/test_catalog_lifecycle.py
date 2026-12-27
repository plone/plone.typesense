"""The permission of the reindex view."""

import unittest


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


if __name__ == "__main__":
    unittest.main()
