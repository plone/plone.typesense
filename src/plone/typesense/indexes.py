import ast
from datetime import date, datetime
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
    """One Plone catalog index, translated both ways.

    Reading a value off an object for indexing is ``get_value``.  Turning a
    Plone query for this index into Typesense search parameters is
    ``get_ts_query``, which most indexes express as a ``filter_by`` expression
    through ``get_ts_filter``.
    """

    #: True  -> this index restricts results (``filter_by``).
    #: False -> this index is full text (``q`` / ``query_by``).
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

    @classmethod
    def _detect_negation(cls, value):
        """Return ``(negated, value)`` for a Plone query record.

        Plone spells exclusion two ways: ``{"not": x}`` and
        ``{"operator": "not", "query": x}``.
        """
        if isinstance(value, dict):
            if "not" in value:
                return True, value["not"]
            if str(value.get("operator", "")).lower() == "not":
                return True, cls._normalize_query(value)
        return False, cls._normalize_query(value)

    @staticmethod
    def _unpack_sequence(query):
        """Turn a stringified list or tuple back into a real sequence.

        Query values that arrive through a request form have already been
        flattened to text, so ``portal_type`` can show up as the literal
        string ``"['Document', 'Folder']"``. Filtering on that as one value
        matches nothing.
        """
        if not isinstance(query, str):
            return query
        stripped = query.strip()
        if not (stripped.startswith(("[", "(")) and stripped.endswith(("]", ")"))):
            return query
        try:
            parsed = ast.literal_eval(stripped)
        except (ValueError, SyntaxError):
            return query
        if isinstance(parsed, (list, tuple, set)):
            return list(parsed)
        return query

    @staticmethod
    def _is_empty(query):
        if query is None or query == "":
            return True
        if isinstance(query, (list, tuple, set)) and not [
            v for v in query if v is not None
        ]:
            return True
        return False

    def get_ts_filter(self, name, value):
        """Return a Typesense ``filter_by`` expression, or None.

        The default covers every index matched exactly: field, keyword,
        boolean, UUID and gopip indexes.
        """
        negated, query = self._detect_negation(value)
        query = self._unpack_sequence(query)
        if self._is_empty(query):
            return None
        if isinstance(query, (list, tuple, set)):
            query = [v for v in query if v is not None]
        builder = TypesenseFilterBuilder()
        if negated:
            return builder.not_equals(name, query).build()
        return builder.equals(name, query).build()

    def get_ts_query(self, name, value):
        """Return this index's contribution to the Typesense search params.

        A dict the assembler merges — ``{"filter_by": ...}`` here, ``{"q":
        ..., "query_by": ...}`` for a full-text index — or None if the index
        has nothing to say about this query.
        """
        expression = self.get_ts_filter(name, value)
        if not expression:
            return None
        return {"filter_by": expression}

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

    def get_ts_filter(self, name, value):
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

    #: Below this many characters a prefix search finds nothing useful, so
    #: fall back to infix matching.
    INFIX_THRESHOLD = 3

    #: How much more a hit in the title is worth than one in the body.
    TITLE_WEIGHT = 2

    def _term(self, value):
        """The bare search term, or None if the query says nothing."""
        query = self._normalize_query(value)
        if not query:
            return None
        if isinstance(query, (list, tuple, set)):
            query = " ".join(str(part) for part in query if part)
        # ZCTextIndex takes a trailing * for prefix matching; Typesense does
        # that on the last token anyway, so the wildcards are noise.
        return str(query).strip().strip("*").strip() or None

    def get_ts_filter(self, name, value):
        """A full-text index only produces a filter when it is negated."""
        negated, _query = self._detect_negation(value)
        if not negated:
            return None
        return super().get_ts_filter(name, value)

    def get_ts_query(self, name, value):
        """Return ``q`` and the fields to match it against.

        Typesense has no query DSL: full text is one ``q`` string matched
        against the fields named in ``query_by``, optionally weighted.
        """
        negated, _query = self._detect_negation(value)
        if negated:
            expression = self.get_ts_filter(name, value)
            return {"filter_by": expression} if expression else None

        term = self._term(value)
        if not term:
            return None

        params = {"q": term}
        if name == "SearchableText":
            # A hit in the title means more than one in the body.
            params["query_by"] = f"{name},Title"
            params["query_by_weights"] = f"1,{self.TITLE_WEIGHT}"
        elif name == "Title":
            params["query_by"] = "Title"
            params["query_by_weights"] = str(self.TITLE_WEIGHT)
        else:
            params["query_by"] = name
        if len(term.strip('"')) < self.INFIX_THRESHOLD:
            params["infix"] = "always"
        return params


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

    def get_ts_filter(self, name, value):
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

    def get_ts_filter(self, name, value):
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



