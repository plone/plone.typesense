from datetime import date, datetime
import time
from Acquisition import aq_base, aq_parent
from DateTime import DateTime
from Missing import MV
from plone.folder.nogopip import GopipIndex
from Products.ExtendedPathIndex.ExtendedPathIndex import ExtendedPathIndex
from Products.PluginIndexes.BooleanIndex.BooleanIndex import BooleanIndex
from Products.PluginIndexes.DateIndex.DateIndex import DateIndex
from Products.PluginIndexes.DateRangeIndex.DateRangeIndex import DateRangeIndex
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from Products.PluginIndexes.KeywordIndex.KeywordIndex import KeywordIndex
from Products.PluginIndexes.util import safe_callable
from Products.PluginIndexes.UUIDIndex.UUIDIndex import UUIDIndex
from Products.ZCTextIndex.ZCTextIndex import ZCTextIndex

from plone.typesense import log
from plone.typesense.filters import TypesenseFilterBuilder


def _one(val):
    """
    if list, return first
    otherwise, return value
    """
    if isinstance(val, (list, set, tuple)):
        return list(val)[0]
    return val


def _epoch(val):
    """Seconds since the epoch, matching how dates are indexed."""
    zdt = _zdt(val)
    if isinstance(zdt, DateTime):
        return int(zdt.utcdatetime().timestamp())
    if isinstance(zdt, (int, float)):
        return int(zdt)
    return None


def _zdt(val):
    if isinstance(val, datetime):
        val = DateTime(val)
    elif isinstance(val, date):
        val = DateTime(datetime.fromordinal(val.toordinal()))
    elif isinstance(val, str):
        val = DateTime(val)
    return val


def get_index(catalog, name):
    catalog = getattr(catalog, "_catalog", catalog)
    try:
        index = aq_base(catalog.getIndex(name))
    except KeyError:
        return None
    index_type = type(index)
    if index_type in INDEX_MAPPING:
        return INDEX_MAPPING[index_type](catalog, index)
    return None


class BaseIndex:
    #: True  -> get_query() returns a Typesense ``filter_by`` expression.
    #: False -> get_query() returns a full-text term for ``q``/``query_by``.
    filter_query = True

    def __init__(self, catalog, index):
        self.catalog = catalog
        self.index = index

    # -- query side ----------------------------------------------------

    @staticmethod
    def _normalize_query(value):
        """Unwrap Plone's ``{"query": ..., "range": ...}`` record form."""
        if isinstance(value, dict):
            return value.get("query", None)
        return value

    @staticmethod
    def _negated(value):
        """Return the ``not`` part of a Plone query record, if any."""
        if isinstance(value, dict):
            return value.get("not", None)
        return None

    def get_query(self, name, value):
        """Return a Typesense ``filter_by`` expression for this index.

        The default covers every index whose values are matched exactly:
        field, keyword, boolean, UUID and gopip indexes.
        """
        negated = self._negated(value)
        if negated is not None:
            return TypesenseFilterBuilder().not_equals(name, negated).build()
        query = self._normalize_query(value)
        if query is None or query == "":
            return None
        if isinstance(query, (list, tuple, set)):
            query = [v for v in query if v is not None]
            if not query:
                return None
        return TypesenseFilterBuilder().equals(name, query).build()

    # -- index side ----------------------------------------------------

    def get_value(self, obj):
        value = None
        attrs = self.index.getIndexSourceNames()
        if len(attrs) > 0:
            attr = attrs[0]
        else:
            attr = ""
        if hasattr(self.index, "index_object"):
            value = self.index._get_object_datum(obj, attr)
        else:
            log.info(f"catalogObject was passed bad index object {self.index}.")
        if value == MV:
            return None
        if isinstance(value, list) and len(value) == 0:
            return None
        return value


class TKeywordIndex(BaseIndex):
    def extract(self, name, data):
        return data[name] or []


class TFieldIndex(BaseIndex):
    pass


class TDateIndex(BaseIndex):
    """
    """

    missing_date = DateTime("1900/01/01")

    def create_mapping(self, name):
        return {"type": "date", "store": True}

    def get_value(self, obj):
        value = super().get_value(obj)
        if isinstance(value, list):
            if len(value) == 0:
                value = None
            else:
                value = value[0]
        if value in ("None", MV, None, ""):
            value = self.missing_date
        if isinstance(value, str):
            value = DateTime(value)
            utcvalue = value.utcdatetime()
            return int(utcvalue.strftime("%s"))
        if isinstance(value, DateTime):
            utcvalue = value.utcdatetime()
            return int(utcvalue.strftime("%s"))
        return value

    def get_query(self, name, value):
        """Dates are indexed as epoch seconds, so compare numerically."""
        range_ = value.get("range") if isinstance(value, dict) else None
        query = self._normalize_query(value)
        if query is None:
            return None
        if range_ is None and isinstance(query, (list, tuple)):
            range_ = "min"

        first = _epoch(_one(query))
        if first is None:
            return None
        builder = TypesenseFilterBuilder()
        if range_ == "min":
            return builder.greater_equal(name, first).build()
        if range_ == "max":
            return builder.less_equal(name, first).build()
        if (
            range_ in ("min:max", "minmax")
            and isinstance(query, (list, tuple))
            and len(query) == 2
        ):
            last = _epoch(query[1])
            if last is None:
                return None
            return builder.range(name, first, last).build()
        # No range given: an exact date match.
        return builder.equals(name, first).build()

    def extract(self, name, data):
        try:
            return DateTime(super().extract(name, data))
        except Exception:  # NOQA W0703
            return None


class TZCTextIndex(BaseIndex):
    filter_query = False

    def create_mapping(self, name):
        return {"type": "text", "index": True, "store": False}

    def get_value(self, obj):
        try:
            fields = self.index._indexed_attrs
        except Exception:  # NOQA W0703
            fields = [self.index._fieldname]
        all_texts = []
        for attr in fields:
            text = getattr(obj, attr, None)
            if text is None:
                continue
            if safe_callable(text):
                text = text()
            if text is None:
                continue
            if text:
                if isinstance(
                    text,
                    (
                        list,
                        tuple,
                    ),
                ):
                    all_texts.extend(text)
                else:
                    all_texts.append(text)
        # Check that we're sending only strings
        all_texts = filter(lambda text: isinstance(text, str), all_texts)
        if all_texts:
            return "\n".join(all_texts)
        return None

    def get_query(self, name, value):
        """Return the search term itself; the assembler puts it into ``q``.

        Typesense has no query DSL: full text is one ``q`` string matched
        against the fields named in ``query_by``.
        """
        query = self._normalize_query(value)
        if not query:
            return None
        if isinstance(query, (list, tuple, set)):
            query = " ".join(str(part) for part in query if part)
        # ZCTextIndex takes a trailing * for prefix matching; Typesense does
        # prefix matching on the last token by default, so drop it.
        return str(query).strip().strip("*").strip() or None


class TBooleanIndex(BaseIndex):
    def create_mapping(self, name):
        return {"type": "boolean"}


class TUUIDIndex(BaseIndex):
    pass


class TExtendedPathIndex(BaseIndex):
    filter_query = True

    def create_mapping(self, name):
        return {
            "properties": {
                "path": {"type": "keyword", "index": True, "store": True},
                "depth": {"type": "integer", "store": True},
            }
        }

    #: Companion fields written alongside ``path``.  Typesense has no prefix
    #: operator in ``filter_by``, so a subtree query cannot be expressed
    #: against the path string.  Instead every ancestor path is indexed as an
    #: array, which turns "is below /a/b" into the exact match
    #: ``path_parents:=/a/b``, and the depth is indexed so the ``depth``
    #: argument of an ExtendedPathIndex query still works.
    PARENTS_FIELD = "path_parents"
    DEPTH_FIELD = "path_depth"

    def get_value(self, obj):
        attrs = self.index.indexed_attrs
        index = self.index.id if attrs is None else attrs[0]
        path = getattr(obj, index, None)
        if path is not None:
            if safe_callable(path):
                path = path()
            if not isinstance(path, (str, tuple)):
                raise TypeError(
                    f"path value must be string or tuple of "
                    f"strings: ({index}, {repr(path)})"
                )
        else:
            try:
                path = obj.getPhysicalPath()
            except AttributeError:
                return None
        if not isinstance(path, str):
            path = "/".join(path)
        segments = [s for s in path.split("/") if s]
        parents = ["/" + "/".join(segments[: i + 1]) for i in range(len(segments))]
        return {
            self.index.id: path,
            self.PARENTS_FIELD: parents,
            self.DEPTH_FIELD: len(segments),
        }

    def extract(self, name, data):
        return data[name]

    def get_query(self, name, value):
        if isinstance(value, str):
            paths = value
            depth = -1
            navtree = False
            navtree_start = 0
        else:
            depth = value.get("depth", -1)
            paths = self._normalize_query(value)
            navtree = value.get("navtree", False)
            navtree_start = value.get("navtree_start", 0)
        if not paths:
            return None
        if isinstance(paths, str):
            paths = [paths]

        alternatives = []
        for path in paths:
            path = path.rstrip("/")
            start = len([s for s in path.split("/") if s])
            if depth == 0:
                # Exactly this object.
                alternatives.append(
                    TypesenseFilterBuilder().equals(name, path).build()
                )
                continue
            builder = TypesenseFilterBuilder().equals(self.PARENTS_FIELD, path)
            if depth != -1:
                end = (navtree_start + depth) if navtree else (start + depth)
                low = start + navtree_start if navtree else start
                builder.range(self.DEPTH_FIELD, low, end)
            alternatives.append(builder.build())

        alternatives = [alt for alt in alternatives if alt]
        if not alternatives:
            return None
        if len(alternatives) == 1:
            return alternatives[0]
        return " || ".join(f"({alt})" for alt in alternatives)


class TGopipIndex(BaseIndex):
    def create_mapping(self, name):
        return {"type": "integer", "store": True}

    def get_value(self, obj):
        parent = aq_parent(obj)
        if hasattr(parent, "getObjectPosition"):
            return parent.getObjectPosition(obj.getId())
        return None


class TDateRangeIndex(BaseIndex):
    def create_mapping(self, name):
        return {
            "properties": {
                f"{name}1": {"type": "date", "store": True},
                f"{name}2": {"type": "date", "store": True},
            }
        }

    def get_value(self, obj):
        if self.index._since_field is None:
            return None
        since = getattr(obj, self.index._since_field, None)
        if safe_callable(since):
            since = since()
        until = getattr(obj, self.index._until_field, None)
        if safe_callable(until):
            until = until()
        if not since or not until:
            return None
        # Two flat int64 fields rather than a nested object: the collection
        # does not enable nested fields, and epoch seconds are what the
        # filters below compare against.
        return {
            f"{self.index.id}1": _epoch(since),
            f"{self.index.id}2": _epoch(until),
        }

    def get_query(self, name, value):
        """``effectiveRange=DateTime()`` means "published at that moment"."""
        query = self._normalize_query(value)
        moment = _epoch(query)
        if moment is None:
            return None
        return (
            TypesenseFilterBuilder()
            .less_equal(f"{name}1", moment)
            .greater_equal(f"{name}2", moment)
            .build()
        )


class TRecurringIndex(TDateIndex):
    pass


INDEX_MAPPING = {
    KeywordIndex: TKeywordIndex,
    FieldIndex: TFieldIndex,
    DateIndex: TDateIndex,
    ZCTextIndex: TZCTextIndex,
    BooleanIndex: TBooleanIndex,
    UUIDIndex: TUUIDIndex,
    ExtendedPathIndex: TExtendedPathIndex,
    GopipIndex: TGopipIndex,
    DateRangeIndex: TDateRangeIndex,
}

try:
    from Products.DateRecurringIndex.index import DateRecurringIndex  # NOQA C0412

    INDEX_MAPPING[DateRecurringIndex] = TRecurringIndex
except ImportError:
    pass



