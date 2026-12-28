"""Translate catalog indexes for Typesense: their values, their queries and their sort keys."""

from calendar import timegm
from datetime import date
from datetime import datetime
from hashlib import blake2b

import ast
import copy
import struct

from Acquisition import aq_base
from Acquisition import aq_parent
from DateTime import DateTime
from Missing import MV
from plone.event.recurrence import recurrence_sequence_ical
from plone.folder.nogopip import GopipIndex
from Products.DateRecurringIndex.index import DateRecurringIndex
from Products.ExtendedPathIndex.ExtendedPathIndex import ExtendedPathIndex
from Products.PluginIndexes.BooleanIndex.BooleanIndex import BooleanIndex
from Products.PluginIndexes.DateIndex.DateIndex import DateIndex
from Products.PluginIndexes.DateRangeIndex.DateRangeIndex import DateRangeIndex
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from Products.PluginIndexes.KeywordIndex.KeywordIndex import KeywordIndex
from Products.PluginIndexes.util import safe_callable
from Products.PluginIndexes.UUIDIndex.UUIDIndex import UUIDIndex
from Products.ZCatalog.query import IndexQuery
from Products.ZCTextIndex.ZCTextIndex import ZCTextIndex

from plone.typesense import log
from plone.typesense.filters import TypesenseFilterBuilder
from plone.typesense.interfaces import Unsupported
from plone.typesense.text import TextSearch
from plone.typesense.text import separate_words
from plone.typesense.text import split_long_text


MIN_INT64 = -(2**63)
MAX_INT64 = 2**63 - 1

#: Prefix of the fields that hold ``exact_key`` numbers, see there.
EXACT_PREFIX = "exact_"

#: Prefix of the fields that hold a ``sort_key``, or the first of several dates.
SORT_PREFIX = "sort_"

#: A filter no document passes: every path has at least one segment.
NOTHING = "path_depth:<0"


def exact_key(value):
    """Return the 64 bit number that stands for ``value`` in exact filters.

    Typesense splits and folds strings even for ``:=``: a filter for ``user:j.doe`` also
    matches ``user:jdoe``, and one for ``/a/b`` also matches ``/ab``.  Numbers are compared
    as they are.
    """
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    if isinstance(value, str):
        data = f"str:{value}"
    elif isinstance(value, (bool, int, float)) and value == int(value):
        data = f"int:{int(value)}"
    else:
        data = f"{type(value).__name__}:{value!r}"
    return int.from_bytes(blake2b(data.encode(), digest_size=8).digest(), "big", signed=True)


def sort_key(value):
    """Return a string that sorts like ``value``, or None for values without an order.

    Typesense ignores case and punctuation when it sorts strings, the hexadecimal digits of a
    value have neither.
    """
    if isinstance(value, str):
        return "s" + value.encode("utf-8", "surrogatepass").hex()
    if isinstance(value, (bool, int, float)):
        bits = struct.unpack(">Q", struct.pack(">d", value))[0]
        return f"n{bits ^ (2**63 if value >= 0 else 2**64 - 1):016x}"
    return None


def epoch(value):
    """Return ``value`` as seconds since the epoch, or None if it is not a date.

    Full minutes, because that is the precision of the catalog's date indexes.
    """
    if isinstance(value, str) and value:
        value = DateTime(value)
    if isinstance(value, DateTime):
        seconds = value.timeTime()
    elif isinstance(value, datetime):
        seconds = value.timestamp()
    elif isinstance(value, date):
        seconds = timegm(value.timetuple())
    elif isinstance(value, (int, float)):
        seconds = value
    else:
        return None
    return int(seconds // 60 * 60)


def json_value(value):
    """Return ``value`` as something JSON can carry."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_value(item) for item in value]
    if isinstance(value, (DateTime, datetime, date)):
        return epoch(value)
    return str(value)


def get_index(catalog, name):
    """Return the translator for the catalog index ``name``, or None if there is none."""
    from plone.typesense.catalogindex import TypesenseIndex

    catalog = getattr(catalog, "_catalog", catalog)
    try:
        index = aq_base(catalog.getIndex(name))
    except KeyError:
        return None
    if isinstance(index, TypesenseIndex):
        index = aq_base(index.replaced)
    translator = INDEX_MAPPING.get(type(index))
    return translator(catalog, index) if translator else None


def _attribute(obj, name):
    value = getattr(obj, name, None)
    return value() if safe_callable(value) else value


class BaseIndex:
    """One catalog index, matched by exact value.

    ``get_schema`` declares the fields of the index, ``get_fields`` returns their values for a
    document, ``get_ts_query`` what a search needs for a query and ``get_sort`` how to sort.
    """

    #: False for the full text indexes, which search instead of filter.
    filter_query = True

    #: Whether the query also searches a text, see ``_get_negation``.
    has_text = False

    #: Whether Typesense counts the values, for a list of all tags or portal types.
    has_facet = False

    def __init__(self, catalog, index):
        self.catalog = catalog
        self.index = index

    @property
    def field(self):
        """The field with the readable value: ``id`` is taken by the document's own id."""
        return "plone_id" if self.index.id == "id" else self.index.id

    # -- documents

    def get_schema(self):
        """Return the fields of this index.

        The readable value is only stored: the filters use the exact keys.
        """
        exact = {"name": EXACT_PREFIX + self.index.id, "type": "int64[]", "optional": True}
        return [
            {"name": self.field, "type": "auto", "index": False, "optional": True},
            {**exact, "facet": True} if self.has_facet else exact,
        ]

    def get_value(self, obj):
        """Return the value the catalog index would index for ``obj``, None if it has none."""
        attributes = self.index.getIndexSourceNames()
        if not hasattr(self.index, "_get_object_datum"):
            log.info("%s cannot tell its values.", self.index)
            return None
        value = self.index._get_object_datum(obj, attributes[0] if attributes else "")
        if value == MV or (isinstance(value, (list, tuple)) and not value):
            return None
        return value

    def get_fields(self, obj):
        """Return the document fields that hold the value of ``obj``."""
        value = self.get_value(obj)
        if value is None:
            return {}
        values = value if isinstance(value, (list, tuple, set)) else [value]
        return {
            self.field: json_value(value),
            EXACT_PREFIX + self.index.id: [exact_key(item) for item in values],
        }

    # -- queries

    def get_record(self, name, value):
        """Return ``value`` parsed the way ZCatalog does it for this index."""
        if isinstance(value, IndexQuery):
            return value
        if isinstance(value, dict) and str(value.get("operator", "")).lower() == "not":
            value = {"not": value.get("query")}
        index = self.index
        try:
            return IndexQuery(
                {name: value}, name, index.query_options, index.operators, index.useOperator
            )
        except ValueError as error:
            raise Unsupported(str(error)) from error

    @staticmethod
    def _unpack_sequence(query):
        """Turn a list that a request form has flattened to text back into a list."""
        if not isinstance(query, str) or not query.strip().startswith(("[", "(")):
            return query
        try:
            parsed = ast.literal_eval(query.strip())
        except (ValueError, SyntaxError):
            return query
        return list(parsed) if isinstance(parsed, (list, tuple, set)) else query

    def _values(self, record):
        values = record.keys
        if len(values) == 1:
            unpacked = self._unpack_sequence(values[0])
            values = unpacked if isinstance(unpacked, list) else values
        return [value for value in values if value is not None]

    def get_ts_filter(self, name, value):
        """Return the ``filter_by`` expression for a query of this index."""
        record = self.get_record(name, value)
        if record.get("usage"):
            raise Unsupported(f"usage of {name}")
        excluded = [exact_key(item) for item in record.get("not") or () if item is not None]
        if record.get("range"):
            if excluded:
                raise Unsupported(f"range and not of {name}")
            return self._range_filter(name, record)
        field = EXACT_PREFIX + name
        keys = [exact_key(item) for item in self._values(record)]
        if excluded and not keys:
            return self._get_negation(field, excluded)
        conditions = TypesenseFilterBuilder()
        if keys and record.operator == "and":
            for key in keys:
                conditions.equals(field, key)
        elif keys:
            conditions.equals(field, keys)
        else:
            return NOTHING
        if excluded:
            conditions.not_equals(field, excluded)
        return conditions.build()

    def _get_negation(self, field, excluded):
        """Return the filter for a query with nothing but "not".

        Like an index of ZCatalog, it leaves out documents without any value. ZCatalog searches
        texts first, and then only takes the excluded documents out of the result.
        """
        conditions = TypesenseFilterBuilder()
        if not self.has_text:
            conditions.greater_equal(field, MIN_INT64)
        return conditions.not_equals(field, excluded).build()

    def _range_filter(self, name, record):
        values = self._values(record)
        if not values or not all(isinstance(value, (int, float)) for value in values):
            raise Unsupported(f"range of {name}")
        return _range(name, record.get("range"), values)

    def get_ts_query(self, name, value):
        """Return the search parameters for a query of this index."""
        return {"filter_by": self.get_ts_filter(name, value)}

    def get_sort(self, name):
        """Return ``(field, filter)`` to sort by this index.

        The filter leaves out the documents without a value, as sorting in ZCatalog does.
        """
        raise Unsupported(f"sorting by {name}")

    @property
    def source_name(self):
        return (self.index.getIndexSourceNames() or [self.index.id])[0]

    def get_filled_index(self, documents):
        """Return a copy of the catalog index with the values of ``(record, document)`` pairs.

        It answers what Typesense has no expression for, such as a range of strings.
        """
        index = copy.copy(aq_base(self.index))
        index._counter = None
        index.clear()
        attribute = self.source_name
        for record, document in documents:
            if self.field in document:
                index.index_object(record, _Values({attribute: document[self.field]}))
        return index


class _Values:
    def __init__(self, values):
        self.__dict__.update(values)


def _range(field, kind, values):
    builder = TypesenseFilterBuilder()
    if "min" in kind and "max" in kind:
        return builder.range(field, min(values), max(values)).build()
    if "min" in kind:
        return builder.greater_equal(field, min(values)).build()
    return builder.less_equal(field, max(values)).build()


class TKeywordIndex(BaseIndex):
    @property
    def has_facet(self):
        """A browser that searches Typesense must not list who else may see an item."""
        return self.index.id != "allowedRolesAndUsers"

    def get_value(self, obj):
        attributes = self.index.getIndexSourceNames()
        return sorted(self.index._get_object_keywords(obj, attributes[0]), key=str) or None


class TFieldIndex(BaseIndex):
    has_facet = True

    def get_schema(self):
        name = SORT_PREFIX + self.index.id
        return [
            *super().get_schema(),
            {"name": name, "type": "string", "sort": True, "optional": True},
        ]

    def get_fields(self, obj):
        fields = super().get_fields(obj)
        key = sort_key(fields.get(self.field))
        return fields if key is None else {**fields, SORT_PREFIX + self.index.id: key}

    def get_sort(self, name):
        return SORT_PREFIX + name, f"{EXACT_PREFIX}{name}:>={MIN_INT64}"


class TUUIDIndex(BaseIndex):
    pass


class TBooleanIndex(BaseIndex):
    def get_schema(self):
        return [{"name": self.field, "type": "bool", "optional": True}]

    def get_fields(self, obj):
        value = self.get_value(obj)
        return {} if value is None else {self.index.id: bool(value)}

    def get_ts_filter(self, name, value):
        keys = self.get_record(name, value).keys
        if not keys:
            return NOTHING
        return TypesenseFilterBuilder().equals(name, bool(keys[0])).build()


class TDateIndex(BaseIndex):
    """Dates are numbers in Typesense, see ``epoch``."""

    def get_schema(self):
        return [{"name": self.field, "type": "int64", "optional": True}]

    def get_fields(self, obj):
        value = self.get_value(obj)
        if isinstance(value, (list, tuple)):
            value = value[0]
        seconds = epoch(value)
        return {} if seconds is None else {self.index.id: seconds}

    def get_ts_filter(self, name, value):
        record = self.get_record(name, value)
        dates = [seconds for seconds in map(epoch, record.keys) if seconds is not None]
        excluded = [epoch(item) for item in record.get("not") or () if item is not None]
        conditions = TypesenseFilterBuilder()
        if dates and record.get("range"):
            conditions.raw(_range(name, record.get("range"), dates))
        elif dates:
            conditions.equals(name, dates)
        elif excluded:
            return self._get_negation(name, excluded)
        else:
            return NOTHING
        if excluded:
            conditions.not_equals(name, excluded)
        return conditions.build()

    def get_sort(self, name):
        return name, f"{name}:>={MIN_INT64}"


class TRecurringIndex(TDateIndex):
    """An event has a date for each of its occurrences."""

    def get_schema(self):
        return [
            {"name": self.field, "type": "int64[]", "optional": True},
            {"name": SORT_PREFIX + self.index.id, "type": "int64", "optional": True},
        ]

    def get_fields(self, obj):
        index = self.index
        start = _attribute(obj, index.id)
        if start is None:
            return {}
        rule = _attribute(obj, index.attr_recurdef) if index.attr_recurdef else None
        dates = [start]
        if rule:
            until = _attribute(obj, index.attr_until) if index.attr_until else None
            dates = recurrence_sequence_ical(start, recrule=rule, until=until)
        seconds = sorted({epoch(value) for value in dates} - {None})
        if not seconds:
            return {}
        return {index.id: seconds, SORT_PREFIX + index.id: seconds[0]}

    def get_sort(self, name):
        return SORT_PREFIX + name, f"{SORT_PREFIX}{name}:>={MIN_INT64}"


class TDateRangeIndex(BaseIndex):
    """Two dates per document, where a missing one means there is no limit."""

    def get_schema(self):
        name = self.index.id
        return [{"name": f"{name}{end}", "type": "int64", "optional": True} for end in (1, 2)]

    def get_fields(self, obj):
        index = self.index
        if index._since_field is None:
            return {}
        since = epoch(_attribute(obj, index._since_field))
        until = epoch(_attribute(obj, index._until_field))
        return {
            f"{index.id}1": MIN_INT64 if since is None else since,
            f"{index.id}2": MAX_INT64 if until is None else until,
        }

    def get_ts_filter(self, name, value):
        """``effectiveRange=DateTime()`` asks what is published at that moment."""
        keys = self.get_record(name, value).keys
        moment = epoch(keys[0]) if keys else None
        if moment is None:
            raise Unsupported(f"{name} without a date")
        builder = TypesenseFilterBuilder()
        return builder.less_equal(f"{name}1", moment).greater_equal(f"{name}2", moment).build()


class TExtendedPathIndex(BaseIndex):
    """Typesense cannot filter by the start of a value.

    A document therefore holds all paths it is below, itself included, and its depth: ``/a/b``
    has the parents ``/a`` and ``/a/b`` and the depth 2.
    """

    def get_schema(self):
        name = self.index.id
        return [
            {"name": name, "type": "string", "index": False, "optional": True},
            {"name": f"{name}_parents", "type": "int64[]", "optional": True},
            {"name": f"{name}_depth", "type": "int32", "optional": True},
        ]

    @property
    def source_name(self):
        # The index looks for an attribute with its own name before it calls getPhysicalPath().
        return (self.index.indexed_attrs or [self.index.id])[0]

    def get_value(self, obj):
        path = getattr(obj, self.source_name, None)
        if path is None:
            path = getattr(obj, "getPhysicalPath", None)
        if safe_callable(path):
            path = path()
        if path is None:
            return None
        if not isinstance(path, (str, tuple)):
            raise TypeError(f"path must be a string or a tuple of strings, not {path!r}")
        return path if isinstance(path, str) else "/".join(path)

    def get_fields(self, obj):
        path = self.get_value(obj)
        if path is None:
            return {}
        parents = _path_and_parents(path)
        name = self.index.id
        return {
            name: path,
            f"{name}_parents": [exact_key(parent) for parent in parents],
            f"{name}_depth": len(parents),
        }

    def get_ts_filter(self, name, value):
        record = self.get_record(name, value)
        if record.get("level") or record.get("not"):
            raise Unsupported(f"level or not of {name}")
        depth = record.get("depth", -1)
        navtree = bool(record.get("navtree", 0))
        start = record.get("navtree_start", 0)
        alternatives = [
            self._navtree(name, path, depth, start) if navtree else self._below(name, path, depth)
            for path in record.keys
        ]
        if not alternatives:
            return NOTHING
        joiner = " && " if record.operator == "and" else " || "
        if len(alternatives) == 1:
            return alternatives[0]
        return joiner.join(f"({alternative})" for alternative in alternatives)

    def _below(self, name, path, depth):
        if not isinstance(path, str):
            raise Unsupported(f"level of {name}")
        parents = _path_and_parents(path)
        level = len(parents)
        builder = TypesenseFilterBuilder()
        if not parents and depth == -1:
            return builder.greater_equal(f"{name}_depth", 0).build()
        if parents:
            builder.equals(f"{name}_parents", exact_key(parents[-1]))
        if depth in (0, 1):
            builder.equals(f"{name}_depth", level + depth)
        elif depth > 1:
            builder.range(f"{name}_depth", level, level + depth)
        return builder.build()

    def _navtree(self, name, path, depth, start):
        """Return the containers on the way to ``path``, or their children for a depth of 1."""
        if not isinstance(path, str) or depth > 1:
            raise Unsupported(f"navigation tree of {name}")
        parents = ["", *_path_and_parents(path)]
        depth = 1 if depth == -1 else depth
        levels = [self._below(name, parent, depth) for parent in parents[start:]]
        return " || ".join(f"({level})" for level in levels) or NOTHING


def _path_and_parents(path):
    segments = [segment for segment in path.split("/") if segment]
    return ["/" + "/".join(segments[: end + 1]) for end in range(len(segments))]


class TGopipIndex(BaseIndex):
    """The position in the folder.

    The catalog reads it from the folder for every search.  Moving one item changes the
    position of others without a reindex, so the documents are no basis for sorting.
    """

    def get_schema(self):
        return [{"name": self.field, "type": "int32", "optional": True}]

    def get_fields(self, obj):
        folder = aq_parent(obj)
        if not hasattr(folder, "getObjectPosition"):
            return {}
        return {self.index.id: folder.getObjectPosition(obj.getId())}

    def get_ts_filter(self, name, value):
        raise Unsupported(f"query of {name}")


class TZCTextIndex(BaseIndex):
    filter_query = False

    @property
    def has_parts(self):
        """Whether the text is sent in parts: only SearchableText has the text of whole files."""
        return self.index.id == "SearchableText"

    def get_schema(self):
        kind = "string[]" if self.has_parts else "string"
        return [{"name": self.field, "type": kind, "optional": True}]

    def get_value(self, obj):
        texts = []
        for attribute in self.index._indexed_attrs:
            text = _attribute(obj, attribute)
            texts.extend(text if isinstance(text, (list, tuple, set)) else [text])
        return "\n".join(text for text in texts if isinstance(text, str) and text) or None

    def get_fields(self, obj):
        text = self.get_value(obj)
        if text is None:
            return {}
        text = separate_words(text)
        return {self.index.id: split_long_text(text) if self.has_parts else text}

    def get_lexicon(self):
        return self.index.__of__(self.catalog).getLexicon()

    def get_search(self, name, value):
        """Return the ``TextSearch`` for a query, None if there is nothing to search for."""
        text = " ".join(str(key) for key in self.get_record(name, value).keys)
        return TextSearch(name, self.get_lexicon(), text) if text else None

    def get_ts_filter(self, name, value):
        search = self.get_search(name, value)
        return search.as_filter() if search else NOTHING

    def get_ts_query(self, name, value):
        search = self.get_search(name, value)
        return search.as_query() if search else {"filter_by": NOTHING}


INDEX_MAPPING = {
    KeywordIndex: TKeywordIndex,
    FieldIndex: TFieldIndex,
    DateIndex: TDateIndex,
    DateRecurringIndex: TRecurringIndex,
    ZCTextIndex: TZCTextIndex,
    BooleanIndex: TBooleanIndex,
    UUIDIndex: TUUIDIndex,
    ExtendedPathIndex: TExtendedPathIndex,
    GopipIndex: TGopipIndex,
    DateRangeIndex: TDateRangeIndex,
}
