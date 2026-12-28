"""The fake server's filter_by engine is test infrastructure, so test it.

Every search assertion in the end-to-end suite is only as trustworthy as this
evaluator: if it silently matched everything, a permission test would pass
without any permission filtering happening.
"""

import unittest

from plone.typesense.tests.fake_typesense import evaluate_filter


DOC = {
    "id": "abc",
    "Title": "My Hovercraft",
    "portal_type": "Document",
    "review_state": "published",
    "allowedRolesAndUsers": ["Anonymous", "Manager"],
    "path": "/plone/folder/doc",
    "path_parents": ["/plone", "/plone/folder", "/plone/folder/doc"],
    "path_depth": 3,
    "created": 1000,
    "effectiveRange1": 500,
    "effectiveRange2": 1500,
    "is_folderish": False,
}


class TestFilterEvaluation(unittest.TestCase):

    def assertMatches(self, expr):
        self.assertTrue(evaluate_filter(expr, DOC), f"{expr!r} should match")

    def assertRejects(self, expr):
        self.assertFalse(evaluate_filter(expr, DOC), f"{expr!r} should not match")

    def test_empty_filter_matches_everything(self):
        self.assertMatches("")

    def test_exact_string_match(self):
        self.assertMatches("portal_type:=`Document`")
        self.assertRejects("portal_type:=`News Item`")

    def test_not_equals(self):
        self.assertRejects("portal_type:!=`Document`")
        self.assertMatches("portal_type:!=`News Item`")

    def test_value_list_matches_any(self):
        self.assertMatches("portal_type:[`News Item`, `Document`]")
        self.assertRejects("portal_type:[`News Item`, `Event`]")

    def test_array_field_matches_any_element(self):
        self.assertMatches("allowedRolesAndUsers:=`Anonymous`")
        self.assertRejects("allowedRolesAndUsers:=`user:bob`")

    def test_array_field_against_a_value_list(self):
        self.assertMatches("allowedRolesAndUsers:[`user:bob`, `Manager`]")
        self.assertRejects("allowedRolesAndUsers:[`user:bob`, `Reviewer`]")

    def test_numeric_comparisons(self):
        self.assertMatches("created:>=1000")
        self.assertMatches("created:<=1000")
        self.assertRejects("created:>1000")
        self.assertRejects("created:<1000")

    def test_numeric_range(self):
        self.assertMatches("path_depth:[2..4]")
        self.assertRejects("path_depth:[4..6]")

    def test_boolean(self):
        self.assertMatches("is_folderish:=false")
        self.assertRejects("is_folderish:=true")

    def test_and(self):
        self.assertMatches("portal_type:=`Document` && review_state:=`published`")
        self.assertRejects("portal_type:=`Document` && review_state:=`private`")

    def test_or(self):
        self.assertMatches("portal_type:=`Event` || review_state:=`published`")
        self.assertRejects("portal_type:=`Event` || review_state:=`private`")

    def test_parentheses_group(self):
        self.assertMatches(
            "(portal_type:=`Event` || portal_type:=`Document`) "
            "&& review_state:=`published`"
        )
        self.assertRejects(
            "(portal_type:=`Event` || portal_type:=`News Item`) "
            "&& review_state:=`published`"
        )

    def test_backticked_value_can_contain_the_operators(self):
        doc = dict(DOC, Title="A && B || C")
        self.assertTrue(evaluate_filter("Title:=`A && B || C`", doc))

    def test_subtree_filter_uses_path_parents(self):
        self.assertMatches("path_parents:=`/plone/folder`")
        self.assertRejects("path_parents:=`/plone/other`")

    def test_effective_range_brackets_a_moment(self):
        expr = "effectiveRange1:<=1000 && effectiveRange2:>=1000"
        self.assertMatches(expr)
        expr = "effectiveRange1:<=100 && effectiveRange2:>=100"
        self.assertRejects(expr)

    def test_missing_field_does_not_match(self):
        self.assertRejects("nonexistent:=`x`")
