"""The search parameters for whole catalog queries."""

from plone import api
from plone.typesense.indexes import exact_key
from plone.typesense.indexes import NOTHING
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.interfaces import Unsupported
from plone.typesense.query import TypesenseQueryAssembler
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from Products.ZCTextIndex.ParseTree import ParseError
from zope.component import getUtility

import unittest


class TestQueryAssembler(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.assembler = TypesenseQueryAssembler(None, getUtility(ITypesenseManager))

    def search(self, **query):
        criteria, sort = self.assembler.normalize(query)
        return self.assembler(criteria), sort

    def text(self, text):
        return self.search(SearchableText=text)[0]

    def test_filters_are_combined(self):
        page, published = exact_key("Document"), exact_key("published")
        params, _sort = self.search(portal_type="Document", review_state="published")
        self.assertEqual("*", params["q"])
        self.assertEqual(
            f"(exact_portal_type:=[{page}]) && (exact_review_state:=[{published}])",
            params["filter_by"],
        )

    def test_no_criteria_match_nothing_as_in_zcatalog(self):
        for query in ({}, {"no_index": 1}, {"SearchableText": ""}):
            self.assertIn(NOTHING, self.search(**query)[0]["filter_by"])

    def test_all_words_have_to_match(self):
        params = self.text("Universität Auenstadt")
        self.assertEqual("universitat auenstadt", params["q"])
        self.assertEqual(0, params["drop_tokens_threshold"])
        self.assertEqual(0, params["num_typos"])
        self.assertFalse(params["prefix"])

    def test_only_the_last_word_can_be_a_start(self):
        params = self.text("Univ* AND Auen*")
        self.assertEqual("auen", params["q"])
        self.assertTrue(params["prefix"])
        self.assertEqual("(SearchableText:univ*)", params["filter_by"])

    def test_a_phrase(self):
        params = self.text('"new york" bagel')
        self.assertEqual('"new york" bagel', params["q"])

    def test_excluded_words(self):
        params = self.text("bagel AND NOT cheese")
        self.assertEqual("bagel", params["q"])
        self.assertEqual("(SearchableText:!cheese)", params["filter_by"])

    def test_alternatives(self):
        params = self.text("(bagel OR toast) AND cheese")
        self.assertEqual("cheese", params["q"])
        self.assertEqual("((SearchableText:bagel || SearchableText:toast))", params["filter_by"])

    def test_matches_in_the_title_come_first(self):
        self.assertEqual(
            "_eval(Title:new && Title:york):desc,_text_match:desc", self.text("New York")["sort_by"]
        )

    def test_two_texts(self):
        params, _sort = self.search(Title="bagel", SearchableText="cheese")
        self.assertEqual("SearchableText", params["query_by"])
        self.assertEqual("(Title:bagel)", params["filter_by"])

    def test_an_invalid_text_raises_the_error_plone_expects(self):
        with self.assertRaises(ParseError):
            self.text("AND")

    def test_sorting_leaves_out_documents_without_a_value(self):
        params, sort = self.search(portal_type="Document", sort_on="modified")
        self.assertEqual("modified:asc", sort)
        self.assertIn("(modified:>=", params["filter_by"])

    def test_sort_orders(self):
        self.assertEqual(
            "sort_getId:desc", self.search(sort_on="getId", sort_order="reverse")[1]
        )
        self.assertEqual(
            "sort_portal_type:asc,sort_sortable_title:desc",
            self.search(
                sort_on=("portal_type", "sortable_title"), sort_order=("ascending", "descending")
            )[1],
        )

    def test_batching_is_no_criterion(self):
        criteria, _sort = self.assembler.normalize({"b_start": 20, "b_size": 10, "sort_limit": 5})
        self.assertEqual({}, criteria)

    def test_the_position_in_the_folder_is_left_to_zcatalog(self):
        with self.assertRaises(Unsupported):
            self.search(SearchableText="a", sort_on="getObjPositionInParent")

    def test_options_as_separate_keys_are_left_to_zcatalog(self):
        with self.assertRaises(Unsupported):
            self.search(modified="2026-12-27", modified_range="min")

    def test_a_text_index_that_was_deleted_matches_nothing(self):
        api.portal.get_tool("portal_catalog").delIndex("SearchableText")
        with self.assertLogs("plone.typesense", "ERROR"):
            params, _sort = self.search(SearchableText="secret", portal_type="Document")
        self.assertIn(NOTHING, params["filter_by"])
