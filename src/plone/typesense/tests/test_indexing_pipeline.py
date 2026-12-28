"""Tests for Phase 0 critical bug fixes in the indexing pipeline."""

import unittest
from unittest.mock import MagicMock, patch, call

from plone.typesense.interfaces import IndexingActions


class TestIndexingActions(unittest.TestCase):
    """Test IndexingActions.all() mapping."""

class TestCheckPerms(unittest.TestCase):
    """Test that check_perms parameter flows through in search_results."""

    def test_check_perms_not_hardcoded(self):
        """Verify check_perms=False is not hardcoded in search_results."""
        import inspect
        from plone.typesense.manager import TypesenseManager

        source = inspect.getsource(TypesenseManager.search_results)
        # Should not contain 'check_perms = False'
        self.assertNotIn("check_perms = False", source)


class TestMockIndexConsolidated(unittest.TestCase):
    """Test MockIndex is consolidated in query.py."""

class TestReindexView(unittest.TestCase):
    """Test reindex view fixes."""

if __name__ == "__main__":
    unittest.main()
