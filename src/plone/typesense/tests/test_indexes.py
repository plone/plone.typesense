"""What the translators write to a document and how they filter by it.

They run on the catalog of a Plone site.  Whether Typesense finds the same content as ZCatalog
is up to ``test_real_typesense_parity.py``.
"""

from datetime import date
from datetime import datetime
from datetime import timezone
from DateTime import DateTime
from plone import api
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.typesense.indexes import epoch
from plone.typesense.indexes import exact_key
from plone.typesense.indexes import get_index
from plone.typesense.indexes import MAX_INT64
from plone.typesense.indexes import MIN_INT64
from plone.typesense.indexes import NOTHING
from plone.typesense.indexes import sort_key
from plone.typesense.interfaces import Unsupported
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from plone.typesense.text import split_long_text
from unittest import mock

import json
import pytz
import unittest


class Content:
    def __init__(self, **values):
        self.__dict__.update(values)


class TestExactKey(unittest.TestCase):
    def test_values_typesense_folds_have_different_keys(self):
        values = ["user:jdoe", "user:j.doe", "user:J.Doe", "user:j_doe", "user:jdöe", ""]
        self.assertEqual(len(values), len({exact_key(value) for value in values}))

    def test_a_key_fits_into_int64(self):
        for value in ("a", "/Plone/a/b", 7, None):
            self.assertTrue(MIN_INT64 <= exact_key(value) <= MAX_INT64)

    def test_the_key_stays_the_same_between_processes(self):
        self.assertEqual(7525302782519247534, exact_key("Anonymous"))

    def test_numbers_that_are_equal_have_the_same_key(self):
        self.assertEqual(exact_key(1), exact_key(True))
        self.assertEqual(exact_key(2), exact_key(2.0))
        self.assertNotEqual(exact_key(1), exact_key("1"))


class TestSortKey(unittest.TestCase):
    def test_keys_sort_like_the_values(self):
        for values in (
            ["", " a", "0001", "A", "B", "a", "a b", "a-b", "ab", "z", "ä"],
            [-20.5, -3, -1, 0, 0.5, 1, 2, 10, 5000],
        ):
            self.assertEqual(sorted(values), values)
            self.assertEqual(values, sorted(reversed(values), key=sort_key))


class TestEpoch(unittest.TestCase):
    def test_all_date_types_give_the_same_minute(self):
        expected = 1798372800
        for value in (
            DateTime("2026/12/27 12:00:30 UTC"),
            datetime(2026, 12, 27, 12, 0, 30, tzinfo=timezone.utc),
            "2026-12-27T12:00:30+00:00",
        ):
            self.assertEqual(expected, epoch(value))
        self.assertEqual(expected - 12 * 3600, epoch(date(2026, 12, 27)))

    def test_no_date(self):
        self.assertIsNone(epoch(None))
        self.assertIsNone(epoch(""))


class IndexTestCase(unittest.TestCase):
    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        self.catalog = api.portal.get_tool("portal_catalog")
        setRoles(self.portal, TEST_USER_ID, ["Manager"])

    def index(self, name):
        return get_index(self.catalog, name)

    def fields(self, index_name, **values):
        return self.index(index_name).get_fields(Content(**values))

    def filter(self, name, value):
        return self.index(name).get_ts_filter(name, value)


class TestFields(IndexTestCase):
    def test_keywords(self):
        fields = self.fields("Subject", Subject=("b", "a", "b"))
        self.assertEqual({"Subject": ["a", "b"], "exact_Subject": _keys("a", "b")}, fields)

    def test_no_keywords(self):
        self.assertEqual({}, self.fields("Subject", Subject=()))

    def test_a_callable_value_is_called(self):
        self.assertEqual("Page", self.fields("Type", Type=lambda: "Page")["Type"])

    def test_the_index_id_does_not_overwrite_the_document_id(self):
        fields = self.fields("id", id="front-page")
        self.assertEqual("front-page", fields["plone_id"])
        self.assertNotIn("id", fields)

    def test_an_empty_string_is_a_value(self):
        self.assertEqual(_keys(""), self.fields("Creator", Creator="")["exact_Creator"])

    def test_a_missing_value(self):
        self.assertEqual({}, self.fields("review_state"))
        self.assertEqual({}, self.fields("review_state", review_state=None))

    def test_a_boolean(self):
        self.assertEqual({"is_folderish": False}, self.fields("is_folderish", is_folderish=False))

    def test_dates(self):
        moment = DateTime("2026/12/27 12:00:00 UTC")
        self.assertEqual({"modified": 1798372800}, self.fields("modified", modified=moment))

    def test_every_occurrence_of_an_event_has_a_date(self):
        start = pytz.utc.localize(datetime(2026, 12, 27, 12, 0))
        fields = self.fields("start", start=start, recurrence="RRULE:FREQ=DAILY;COUNT=3")
        first = 1798372800
        self.assertEqual([first, first + 86400, first + 2 * 86400], fields["start"])
        self.assertEqual(first, fields["sort_start"])

    def test_content_without_a_publication_range_is_always_visible(self):
        fields = self.fields("effectiveRange", effective=None, expires=None)
        self.assertEqual({"effectiveRange1": MIN_INT64, "effectiveRange2": MAX_INT64}, fields)

    def test_a_path_has_the_keys_of_all_paths_above(self):
        fields = self.fields("path", getPhysicalPath=lambda: ("", "Plone", "a", "b"))
        self.assertEqual("/Plone/a/b", fields["path"])
        self.assertEqual(3, fields["path_depth"])
        self.assertEqual(_keys("/Plone", "/Plone/a", "/Plone/a/b"), fields["path_parents"])

    def test_punctuation_that_typesense_would_drop_separates_words(self):
        fields = self.fields("Title", Title="L’eau „2020–2024“ e.g. m²")
        self.assertEqual("L’ eau „2020– 2024“ e.g. m2", fields["Title"])

    def test_a_long_text_is_sent_in_parts(self):
        words = [str(number) for number in range(7)]
        with (
            mock.patch("plone.typesense.text.WORDS_PER_PART", 4),
            mock.patch("plone.typesense.text.REPEATED_WORDS", 1),
        ):
            for count, parts in ((0, [""]), (4, ["0 1 2 3"]), (7, ["0 1 2 3 ", "3 4 5 6"])):
                self.assertEqual(parts, split_long_text(" ".join(words[:count])))
            self.assertEqual(["0 1 2 3 ", "3 4!"], split_long_text("0 1 2 3 4!"))
            text = self.fields("SearchableText", SearchableText=" ".join(words))
            title = self.fields("Title", Title=" ".join(words))
        self.assertEqual({"SearchableText": ["0 1 2 3 ", "3 4 5 6"]}, text)
        self.assertEqual({"Title": "0 1 2 3 4 5 6"}, title)

    def test_all_values_can_be_sent_as_json(self):
        page = api.content.create(self.portal, "Document", "page", title="Page")
        for name in self.catalog.indexes():
            json.dumps(self.index(name).get_fields(page))

    def test_every_field_is_declared(self):
        page = api.content.create(self.portal, "Document", "page", title="Page")
        for name in self.catalog.indexes():
            index = self.index(name)
            declared = {field["name"] for field in index.get_schema()}
            self.assertLessEqual(index.get_fields(page).keys(), declared, name)


class TestFilters(IndexTestCase):
    def test_one_value(self):
        self.assertEqual(
            f"exact_portal_type:=[{exact_key('News Item')}]",
            self.filter("portal_type", "News Item"),
        )

    def test_a_list_a_form_has_flattened_to_text(self):
        self.assertEqual(
            self.filter("portal_type", ["Document", "Event"]),
            self.filter("portal_type", "['Document', 'Event']"),
        )

    def test_all_keywords_with_the_operator_and(self):
        first, second = _keys("a", "b")
        self.assertEqual(
            f"exact_Subject:={first} && exact_Subject:={second}",
            self.filter("Subject", {"query": ["a", "b"], "operator": "and"}),
        )

    def test_query_and_not_together(self):
        wanted, unwanted = _keys("a", "b")
        self.assertEqual(
            f"exact_Subject:=[{wanted}] && exact_Subject:!=[{unwanted}]",
            self.filter("Subject", {"query": "a", "not": "b"}),
        )

    def test_nothing_but_not_only_finds_documents_with_a_value(self):
        (unwanted,) = _keys("a")
        for name in ("Subject", "portal_type"):
            self.assertEqual(
                f"exact_{name}:>={MIN_INT64} && exact_{name}:!=[{unwanted}]",
                self.filter(name, {"not": "a"}),
            )
        day = DateTime("2026/12/01 UTC")
        self.assertEqual(
            f"expires:>={MIN_INT64} && expires:!=[{epoch(day)}]",
            self.filter("expires", {"not": day}),
        )

    def test_an_empty_list_matches_nothing(self):
        for name in ("portal_type", "Subject", "is_folderish", "modified", "path"):
            self.assertEqual(NOTHING, self.filter(name, []), name)

    def test_dates(self):
        first, last = DateTime("2026/12/01 UTC"), DateTime("2026/12/27 UTC")
        start, end = epoch(first), epoch(last)
        self.assertEqual(
            f"modified:[{start}..{end}]",
            self.filter("modified", {"query": (first, last), "range": "min:max"}),
        )
        self.assertEqual(
            f"modified:>={start}", self.filter("modified", {"query": first, "range": "min"})
        )
        self.assertEqual(
            f"modified:<={end}", self.filter("modified", {"query": last, "range": "max"})
        )

    def test_the_publication_range(self):
        now = DateTime("2026/12/27 12:00:00 UTC")
        self.assertEqual(
            "effectiveRange1:<=1798372800 && effectiveRange2:>=1798372800",
            self.filter("effectiveRange", now),
        )

    def test_paths(self):
        key = exact_key("/Plone/a")
        self.assertEqual(f"path_parents:={key}", self.filter("path", "/Plone/a"))
        self.assertEqual(f"path_parents:={key}", self.filter("path", "/Plone/a/"))
        self.assertEqual(
            f"path_parents:={key} && path_depth:=2",
            self.filter("path", {"query": "/Plone/a", "depth": 0}),
        )
        self.assertEqual(
            f"path_parents:={key} && path_depth:=3",
            self.filter("path", {"query": "/Plone/a", "depth": 1}),
        )

    def test_text(self):
        self.assertEqual("Title:new && Title:york", self.filter("Title", "New York"))
        self.assertEqual("Title:universitat*", self.filter("Title", "Universität*"))
        self.assertEqual("(Title:a || Title:b)", self.filter("Title", "a OR b"))
        self.assertEqual("Title:a && Title:!b", self.filter("Title", "a AND NOT b"))

    def test_what_typesense_cannot_express(self):
        for name, value in (
            ("getId", {"query": ("a", "c"), "range": "min:max"}),
            ("path", {"query": "/a", "level": 1}),
            ("path", {"query": "/a", "navtree": True, "depth": 2}),
            ("Title", '"new york"'),
            ("getObjPositionInParent", 1),
        ):
            with self.assertRaises(Unsupported, msg=name):
                self.filter(name, value)


def _keys(*values):
    return [exact_key(value) for value in values]
