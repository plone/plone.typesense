"""Tests for BrainFactory and TypesenseBrain — Typesense result format."""
import ast
import os
import unittest
from unittest.mock import MagicMock

from plone.typesense.result import BrainFactory, TypesenseBrain


RESULT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "result.py"
)


class TestTypesenseBrain(unittest.TestCase):
    """Test TypesenseBrain with Typesense document format."""

    def test_getPath_flat_string(self):
        brain = TypesenseBrain({"path": "/plone/doc1"}, MagicMock())
        self.assertEqual(brain.getPath(), "/plone/doc1")

    def test_getattr_returns_record_value(self):
        brain = TypesenseBrain({"Title": "My Doc", "path": "/p"}, MagicMock())
        self.assertEqual(brain.Title, "My Doc")

    def test_getattr_raises_for_missing(self):
        brain = TypesenseBrain({"path": "/p"}, MagicMock())
        with self.assertRaises(AttributeError):
            _ = brain.nonexistent

    def test_has_key(self):
        brain = TypesenseBrain({"path": "/p", "Title": "T"}, MagicMock())
        self.assertTrue(brain.has_key("Title"))
        self.assertFalse(brain.has_key("Missing"))

    def test_contains(self):
        brain = TypesenseBrain({"path": "/p"}, MagicMock())
        self.assertIn("path", brain)
        self.assertNotIn("missing", brain)

    def test_getRID_returns_minus_one(self):
        brain = TypesenseBrain({"path": "/p"}, MagicMock())
        self.assertEqual(brain.getRID(), -1)


class TestBrainFactorySource(unittest.TestCase):
    """Verify BrainFactory uses Typesense format, not ES format."""

    def setUp(self):
        with open(RESULT_PATH) as f:
            self.source = f.read()

    def test_uses_snippets_key(self):
        """Typesense highlights use 'snippets', not direct lists."""
        self.assertIn('"snippets"', self.source)


class TestBrainFactory(unittest.TestCase):
    """Test BrainFactory processes Typesense result format."""

    def _make_manager(self, highlight=False, highlight_threshold=500):
        mgr = MagicMock()
        mgr.highlight = highlight
        mgr.highlight_threshold = highlight_threshold
        mgr.catalog._catalog = MagicMock()
        return mgr

    def _make_result(self, path="/plone/doc1", highlights=None):
        result = {"document": {"path": path, "Title": "Doc"}}
        if highlights:
            result["highlights"] = highlights
        return result

    def test_extracts_path_from_document(self):
        """BrainFactory reads path from result['document']['path']."""
        mgr = self._make_manager()
        factory = BrainFactory(mgr)
        result = self._make_result()

        with unittest.mock.patch("plone.typesense.result.get_brain_from_path") as mock_get:
            mock_brain = MagicMock()
            mock_get.return_value = mock_brain
            brain = factory(result)
            mock_get.assert_called_once_with(mgr.catalog._catalog, "/plone/doc1")
            self.assertEqual(brain, mock_brain)

    def test_falls_back_to_typesense_brain(self):
        """When ZCatalog brain not found, creates TypesenseBrain."""
        mgr = self._make_manager()
        mgr.get_record_by_path.return_value = {"path": "/plone/doc1", "Title": "Doc"}
        factory = BrainFactory(mgr)

        with unittest.mock.patch("plone.typesense.result.get_brain_from_path", return_value=None):
            brain = factory(self._make_result())
            self.assertIsInstance(brain, TypesenseBrain)

    def test_returns_none_when_no_path(self):
        mgr = self._make_manager()
        factory = BrainFactory(mgr)
        result = {"document": {}}
        brain = factory(result)
        self.assertIsNone(brain)

    def test_no_highlight_when_disabled(self):
        mgr = self._make_manager(highlight=False)
        factory = BrainFactory(mgr)

        with unittest.mock.patch("plone.typesense.result.get_brain_from_path") as mock_get:
            mock_brain = MagicMock()
            mock_get.return_value = mock_brain
            factory(self._make_result(highlights=[
                {"field": "SearchableText", "snippets": ["test"]}
            ]))
            mock_brain.__setitem__.assert_not_called()

    def test_highlight_snippet_replaces_the_description(self):
        """A snippet is attached as an attribute.

        Catalog brains are Record instances, not mappings: the old code did
        brain["Description"] = ..., which brains do not support.
        """
        mgr = self._make_manager(highlight=True)
        factory = BrainFactory(mgr)

        class FakeBrain:
            Description = "the stored description"

        brain = FakeBrain()
        with unittest.mock.patch(
            "plone.typesense.result.get_brain_from_path", return_value=brain
        ):
            factory(
                self._make_result(
                    highlights=[
                        {"field": "SearchableText", "snippets": ["a <mark>hit</mark>"]}
                    ]
                )
            )
        self.assertEqual("a <mark>hit</mark>", brain.Description)

    def test_highlight_threshold_limits_the_snippet(self):
        mgr = self._make_manager(highlight=True)
        mgr.highlight_threshold = 10
        factory = BrainFactory(mgr)

        class FakeBrain:
            Description = ""

        brain = FakeBrain()
        with unittest.mock.patch(
            "plone.typesense.result.get_brain_from_path", return_value=brain
        ):
            factory(
                self._make_result(
                    highlights=[
                        {
                            "field": "SearchableText",
                            "snippets": ["x" * 8, "y" * 8, "z" * 8],
                        }
                    ]
                )
            )
        self.assertNotIn("z" * 8, brain.Description)
        self.assertIn("x" * 8, brain.Description)

    def test_a_brain_that_refuses_the_snippet_is_still_returned(self):
        """Losing a snippet must not lose the search result."""
        mgr = self._make_manager(highlight=True)
        factory = BrainFactory(mgr)

        class ReadOnlyBrain:
            def __setattr__(self, name, value):
                raise AttributeError(name)

        brain = ReadOnlyBrain()
        with unittest.mock.patch(
            "plone.typesense.result.get_brain_from_path", return_value=brain
        ):
            returned = factory(
                self._make_result(
                    highlights=[{"field": "SearchableText", "snippets": ["hit"]}]
                )
            )
        self.assertIs(brain, returned)


if __name__ == "__main__":
    unittest.main()
