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
        """Return the Typesense search parameters for a Plone query.

        Each index contributes a fragment through ``get_ts_query``; this
        merges them into the one flat parameter set Typesense takes.
        """
        filters = []
        terms = []
        fields = []  # ordered [(field, weight)], deduplicated
        extras = {}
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
                part = index.get_ts_query(key, value)
            except Exception:  # NOQA W0703
                log.warning(
                    "Could not build Typesense search parameters for %s=%r",
                    key,
                    value,
                    exc_info=True,
                )
                continue
            if not part:
                continue
            if part.get("filter_by"):
                filters.append(part["filter_by"])
            if part.get("q"):
                if part["q"] not in terms:
                    terms.append(part["q"])
                self._merge_query_by(fields, part)
            for extra in ("infix",):
                if part.get(extra):
                    extras[extra] = part[extra]

        params = {
            # Typesense requires query_by even for the match-everything q=*,
            # and rejects the search outright if it names a field the
            # collection does not have.
            "q": " ".join(terms) if terms else "*",
            "query_by": ",".join(f for f, _w in fields)
            if fields
            else ",".join(DEFAULT_QUERY_BY),
        }
        weights = [w for _f, w in fields]
        if fields and any(w != "1" for w in weights):
            params["query_by_weights"] = ",".join(weights)
        if filters:
            params["filter_by"] = " && ".join(
                f"({f})" if len(filters) > 1 else f for f in filters
            )
        params.update(extras)
        return params

    @staticmethod
    def _merge_query_by(fields, part):
        """Fold one index's query_by (and weights) into the running list.

        ``query_by_weights`` has to stay the same length as ``query_by``, so
        the two are carried together as pairs.
        """
        names = [n.strip() for n in part.get("query_by", "").split(",") if n.strip()]
        weights = [
            w.strip() for w in str(part.get("query_by_weights", "")).split(",")
            if w.strip()
        ]
        seen = {name for name, _weight in fields}
        for position, name in enumerate(names):
            if name in seen:
                continue
            weight = weights[position] if position < len(weights) else "1"
            fields.append((name, weight))
            seen.add(name)


#: The name the ZCML registration and the tests use.
TypesenseQueryAssembler = QueryAssembler
