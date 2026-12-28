"""Translate a Plone catalog query into Typesense search parameters.

A Typesense search is a flat set of parameters: ``q`` is searched in the ``query_by`` fields,
``filter_by`` is a boolean expression and ``sort_by`` a list like ``field:asc``.
"""

from functools import cached_property
from zope.interface import implementer

from plone.typesense import log
from plone.typesense.indexes import get_index
from plone.typesense.indexes import NOTHING
from plone.typesense.interfaces import IQueryAssembler
from plone.typesense.interfaces import Unsupported
from plone.typesense.read_permissions import get_restricted_names
from plone.typesense.utils import get_ts_only_indexes


#: Plone query keys that steer the search rather than restrict it.
CONTROL_KEYS = frozenset({
    "b_start",
    "b_size",
    "sort_on",
    "sort_order",
    "sort_limit",
    "show_inactive",
    "use_navigation_root",
})

DESCENDING = ("descending", "reverse")

#: Typesense sorts by three fields at most.
MAX_SORT_FIELDS = 3


def as_list(value):
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return list(value or ())


@implementer(IQueryAssembler)
class QueryAssembler:
    def __init__(self, request, manager):
        self.manager = manager
        self.catalog = manager.catalog
        self.request = request
        self._sort_filters = []

    @cached_property
    def restricted_names(self):
        return get_restricted_names()

    def _get_index(self, name):
        if name in self.restricted_names:
            raise Unsupported(f"the read permission of the field {name}")
        return get_index(self.catalog, name)

    def normalize(self, query):
        """Return the query without its Plone-only keys, and the ``sort_by`` for it.

        Without ``sort_on`` the best matches come first.
        """
        query = dict(query)
        fields = as_list(query.pop("sort_on", None))
        orders = as_list(query.pop("sort_order", None)) or ["ascending"]
        for key in CONTROL_KEYS - {"sort_on", "sort_order"}:
            query.pop(key, None)
        if len(fields) > MAX_SORT_FIELDS:
            raise Unsupported(f"sorting by {len(fields)} indexes")
        sort_by = []
        self._sort_filters = []
        for position, name in enumerate(fields):
            index = self._get_index(name)
            if index is None:
                raise Unsupported(f"sorting by {name}")
            field, condition = index.get_sort(name)
            order = orders[position] if position < len(orders) else orders[0]
            sort_by.append(f"{field}:{'desc' if order.lower() in DESCENDING else 'asc'}")
            self._sort_filters.append(condition)
        return query, ",".join(sort_by)

    def __call__(self, dquery):
        """Return the Typesense search parameters for a query from ``normalize``."""
        catalog = self.catalog._catalog
        filters = []
        texts = []
        for name, value in dquery.items():
            if name in CONTROL_KEYS:
                continue
            if name not in catalog.indexes:
                if name in get_ts_only_indexes():
                    log.error("%s is missing in portal_catalog, run the upgrade steps.", name)
                    filters.append(NOTHING)
                continue
            index = self._get_supported_index(name, dquery)
            if index.filter_query:
                filters.append(index.get_ts_query(name, value)["filter_by"])
            else:
                texts.append((name, value, index))
        params = self._search_texts(texts, filters)
        if not filters and "q" not in params:
            filters.append(NOTHING)
        params = {"q": "*", "query_by": "Title"} | params
        filters += self._sort_filters
        if filters:
            params["filter_by"] = " && ".join(f"({expression})" for expression in filters)
        return params

    def _get_supported_index(self, name, query):
        indexes = self.catalog._catalog.indexes
        index = self._get_index(name)
        if index is None:
            raise Unsupported(f"the type of the index {name}")
        if any(key.startswith(f"{name}_") and key not in indexes for key in query):
            raise Unsupported(f"options of {name} as separate keys")
        index.has_text = any(map(self._is_text, query))
        return index

    def _is_text(self, name):
        index = get_index(self.catalog, name)
        return index is not None and not index.filter_query

    def get_supported_part(self, query):
        """Return the names of the indexes that Typesense can evaluate, a search for them and
        whether that is a text search.

        ZCatalog evaluates the other criteria and combines the results.
        """
        names, filters, text, is_text = [], [], {}, False
        for name in sorted(query, key=lambda name: name != "SearchableText"):
            if name not in self.catalog._catalog.indexes:
                continue
            try:
                index = self._get_supported_index(name, query)
                if index.filter_query or text:
                    filters.append(index.get_ts_filter(name, query[name]))
                else:
                    text = index.get_ts_query(name, query[name])
            except Unsupported as reason:
                log.debug("portal_catalog has to evaluate %s: %s", name, reason)
            else:
                names.append(name)
                is_text = is_text or not index.filter_query
        if "filter_by" in text:
            filters.append(text.pop("filter_by"))
        if filters:
            text["filter_by"] = " && ".join(f"({expression})" for expression in filters)
        return names, text, is_text

    @staticmethod
    def _search_texts(texts, filters):
        """Search one text and turn the others into filters, all of them have to match."""
        if not texts:
            return {}
        texts = sorted(texts, key=lambda text: text[0] != "SearchableText")
        name, value, index = texts[0]
        params = index.get_ts_query(name, value)
        for name, value, index in texts[1:]:
            filters.append(index.get_ts_filter(name, value))
        if "filter_by" in params:
            filters.append(params.pop("filter_by"))
        return params


#: The name the ZCML registration and the tests use.
TypesenseQueryAssembler = QueryAssembler
