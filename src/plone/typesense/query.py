"""Translate a Plone catalog query into Typesense search parameters.

Typesense has no query DSL.  A search is a flat set of parameters:

    ``q``          the full-text term
    ``query_by``   the fields ``q`` is matched against
    ``filter_by``  a boolean expression over exact / range conditions
    ``sort_by``    ``field:asc`` pairs
    ``page`` / ``per_page``

So the assembler splits a Plone query in two: full-text indexes feed ``q`` and
``query_by``, everything else becomes ``filter_by``.
"""

from plone.typesense import log
from plone.typesense.indexes import TZCTextIndex
from plone.typesense.indexes import get_index
from plone.typesense.interfaces import IQueryAssembler
from plone.typesense.utils import get_ts_only_indexes
from zope.interface import implementer


#: Plone query keys that steer the search rather than restrict it.
CONTROL_KEYS = frozenset(
    {
        "b_start",
        "b_size",
        "sort_on",
        "sort_order",
        "sort_limit",
        "show_inactive",
        "use_navigation_root",
    }
)

#: Fields worth full-text searching when the query names no text index.
DEFAULT_QUERY_BY = ("SearchableText", "Title", "Description")

DESCENDING = ("descending", "reverse", "desc")


@implementer(IQueryAssembler)
class QueryAssembler:
    def __init__(self, request, manager):
        self.manager = manager
        self.catalog = manager.catalog
        self.request = request

    def normalize(self, query):
        """Split the Plone-only keys off ``query`` and build ``sort_by``.

        Returns ``(query, sort_by)`` where ``sort_by`` is a Typesense sort
        expression such as ``"sortable_title:asc"``.
        """
        query = dict(query)
        sort = query.pop("sort_on", None)
        sort_order = query.pop("sort_order", "asc")
        sort_order = "desc" if sort_order in DESCENDING else "asc"

        sort_on = []
        if sort:
            for sort_str in str(sort).split(","):
                sort_str = sort_str.strip()
                if sort_str:
                    sort_on.append(f"{sort_str}:{sort_order}")
        # Relevance is Typesense's own match score, and it is only meaningful
        # once there is something to score, so it goes last.
        sort_on.append("_text_match:desc")

        for key in ("b_size", "b_start", "sort_limit"):
            query.pop(key, None)
        return query, ",".join(sort_on)

    def __call__(self, dquery):
        """Return the Typesense search parameters for a Plone query."""
        filters = []
        text_terms = {}
        catalog = self.catalog._catalog
        idxs = catalog.indexes.keys()
        ts_only_indexes = get_ts_only_indexes()

        for key, value in dquery.items():
            if key in CONTROL_KEYS:
                continue
            if key not in idxs and key not in ts_only_indexes:
                continue
            index = get_index(catalog, key)
            if index is None and key in ts_only_indexes:
                # The catalog index was dropped for performance, but the data
                # is still in Typesense, so treat it as full text.
                index = TZCTextIndex(catalog, key)
            if index is None:
                continue
            try:
                qq = index.get_query(key, value)
            except Exception:  # NOQA W0703
                log.warning(
                    "Could not build a Typesense filter for %s=%r", key, value,
                    exc_info=True,
                )
                continue
            if not qq:
                continue
            if index.filter_query:
                filters.append(qq)
            else:
                text_terms[key] = qq

        params = {"q": "*", "query_by": ",".join(self._query_by(text_terms))}
        if text_terms:
            params["q"] = self._search_term(text_terms)
        if filters:
            params["filter_by"] = " && ".join(
                f"({f})" if len(filters) > 1 else f for f in filters
            )
        return params

    def _search_term(self, text_terms):
        """Reduce the queried text indexes to the single ``q`` Typesense takes.

        Plone can ask for different text in different indexes; Typesense
        cannot express that, so the terms are joined. In practice a Plone
        query carries one, ``SearchableText``.
        """
        if len(text_terms) == 1:
            return next(iter(text_terms.values()))
        ordered = sorted(
            text_terms.items(),
            key=lambda item: (item[0] != "SearchableText", item[0]),
        )
        seen = []
        for _name, term in ordered:
            if term not in seen:
                seen.append(term)
        return " ".join(seen)

    def _query_by(self, text_terms):
        """The fields ``q`` is matched against.

        Typesense requires ``query_by`` even for the match-everything ``q=*``,
        and rejects the whole search if it names a field the collection does
        not have — so only the fields actually queried are listed.
        """
        return list(text_terms) if text_terms else list(DEFAULT_QUERY_BY)


#: The name the ZCML registration and the tests use.
TypesenseQueryAssembler = QueryAssembler
