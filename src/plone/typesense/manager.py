from AccessControl import getSecurityManager
from collections import Counter
from collections.abc import Iterable
from collections.abc import Iterator
from DateTime import DateTime
from itertools import chain
from plone import api
from Products.CMFCore.indexing import processQueue
from Products.CMFPlone.CatalogTool import CatalogTool
from Products.ZCTextIndex.ParseTree import ParseError
from Products.ZCTextIndex.ParseTree import QueryError
from zope.component import getUtility
from zope.interface.interfaces import ComponentLookupError
from zope.component import queryUtility
from zope.interface import implementer
from ZTUtils.Lazy import LazyMap

from plone.typesense import interfaces
from plone.typesense import log
from plone.typesense import utils
from plone.typesense.filters import TypesenseFilterBuilder
from plone.typesense.global_utilities.typesense import decode_export
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.global_utilities.typesense import TypesenseUnavailable
from plone.typesense.indexes import exact_key
from plone.typesense.indexes import EXACT_PREFIX
from plone.typesense.indexes import get_index
from plone.typesense.interfaces import Unsupported
from plone.typesense.query import as_list
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.result import BrainFactory
from plone.typesense.result import MAX_PAGE_SIZE
from plone.typesense.result import TypesenseResult


#: Typesense rejects more searches than this in one request.
MAX_SEARCHES = 50

#: More than any index has, the default is 10.
MAX_FACET_VALUES = 1_000_000

#: Without these Typesense only looks at a few of the words that start with ``univ``.
#: ``exhaustive_search`` is no alternative, it also returns documents with only one of the words.
SEARCH_DEFAULTS = {"max_candidates": 1_000_000, "max_filter_by_candidates": 1_000_000}


#: The values of the keys seen so far.  A key depends on nothing but its value.
_VALUES = {}

#: Each process keeps this many values at most, for all sites together.
MAX_VALUES = 100_000


def _remember_values(values):
    """Keep the values of these keys for the next time."""
    if len(_VALUES.keys() | values.keys()) > MAX_VALUES:
        _VALUES.clear()
    if len(values) <= MAX_VALUES:
        _VALUES.update(values)


def _values_of(document, field):
    value = document.get(field)
    return value if isinstance(value, list) else [] if value is None else [value]


@implementer(interfaces.ITypesenseManager)
class TypesenseManager:
    """
    """

    _catalog: CatalogTool = None

    @property
    def catalog(self):
        return api.portal.get_tool("portal_catalog")

    def _setting(self, name, default):
        """Read one control panel record, falling back to ``default``."""
        settings = utils.get_settings()
        value = getattr(settings, name, None) if settings is not None else None
        return default if value is None else value

    @property
    def enabled(self):
        try:
            return bool(self.connector.enabled)
        except ComponentLookupError:
            # The patches of portal_catalog stay when a test layer removes the registrations.
            return False

    @property
    def active(self) -> bool:
        """Whether a search may be routed to Typesense at all.

        Deliberately not a health check: this is consulted on every single
        catalog query, and an HTTP round trip per query to ask whether
        Typesense is up would cost more than the occasional failed search,
        which falls back to the catalog anyway.
        """
        if not self.enabled:
            return False
        return bool(self.connector.get_api_key)

    @property
    def collection_name(self) -> str:
        """The Typesense collection this site reads from."""
        return self.connector.collection_base_name

    @property
    def bulk_size(self) -> int:
        """Bulk size of TypeSense calls."""
        return int(self._setting("bulk_size", 50))

    @property
    def highlight(self):
        """Is search highlighting enabled in the control panel."""
        return bool(self._setting("highlight", False))

    @property
    def raise_search_exception(self) -> bool:
        """Let search errors propagate instead of falling back to the catalog.

        Off by default: a Typesense outage must not take the site down.
        """
        return bool(self._setting("raise_search_exception", False))

    @property
    def highlight_start_tag(self) -> str:
        """Markup wrapped around each matched term in a snippet."""
        return self._setting("highlight_start_tag", "<mark>")

    @property
    def highlight_end_tag(self) -> str:
        return self._setting("highlight_end_tag", "</mark>")

    @property
    def highlight_fields(self) -> list:
        """Which fields Typesense should return snippets for."""
        return list(
            self._setting(
                "highlight_fields", ["Title", "Description", "SearchableText"]
            )
        )

    @property
    def highlight_threshold(self) -> int:
        """How many characters of highlighted snippet to keep per result."""
        return int(self._setting("highlight_threshold", 250))

    def get_highlight_params(self) -> dict:
        if not self.highlight:
            return {"highlight_fields": "none", "highlight_full_fields": "none"}
        return {
            "highlight_start_tag": self.highlight_start_tag,
            "highlight_end_tag": self.highlight_end_tag,
            "highlight_fields": ",".join(self.highlight_fields),
        }

    @property
    def connector(self):
        return getUtility(ITypesenseConnector)

    @staticmethod
    def _send_changes():
        """Let the search find what the current transaction has changed."""
        processor = queryUtility(interfaces.ITypesenseSearchIndexQueueProcessor, name="typesense")
        if processor is not None:
            processor.send_changes()

    @staticmethod
    def _load_before_changes(result):
        """Load all pages of a result before the current transaction changes any document.

        ``for brain in catalog(review_state="private")`` would skip content while it publishes it.
        """
        processor = queryUtility(interfaces.ITypesenseSearchIndexQueueProcessor, name="typesense")
        if processor is not None and not result.is_complete:
            processor.open_results.add(result)

    def _run(self, searches: list) -> list:
        """Run several searches in one request and return the raw responses.

        ``multi_search`` is a POST request: the groups of a user can make a filter longer than
        the 4000 characters Typesense accepts in a URL.
        """
        self._send_changes()
        connector = self.connector
        name = connector.collection_base_name
        searches = [{**SEARCH_DEFAULTS, **search, "collection": name} for search in searches]
        log.debug("Typesense searches: %r", searches)
        with connector.request() as client:
            responses = client.multi_search.perform({"searches": searches}, {})
        for response in responses["results"]:
            if "error" in response:
                raise TypesenseError(response["error"], response.get("code", 1))
        return responses["results"]

    def load_pages(self, query: dict, sort: str, starts: Iterable[int], size: int) -> list:
        """Return the responses with ``size`` hits from each of these positions on."""
        # The filter has to hide what Typesense rejects now.
        self._send_changes()
        params = {**self.get_highlight_params(), **query, "limit": size}
        params["include_fields"] = "id,path"
        filters = [params.get("filter_by"), self._get_unsent_filter()]
        if any(filters):
            params["filter_by"] = " && ".join(filter(None, filters))
        if sort:
            params["sort_by"] = sort
        searches = [{**params, "offset": start} for start in starts]
        pages = []
        for first in range(0, len(searches), MAX_SEARCHES):
            pages += self._run(searches[first : first + MAX_SEARCHES])
        return pages

    def get_document(self, hit: dict) -> dict:
        """Return the document of a hit without its full text."""
        connector = self.connector
        documents = connector.get_client().collections[connector.collection_base_name].documents
        try:
            return documents[hit["id"]].retrieve({"exclude_fields": "SearchableText"})
        except Exception:  # NOQA W0703 - the hit itself is good enough
            log.debug("Could not load the document %r", hit)
            return hit

    def search(self, query: dict) -> LazyMap:
        """Return the catalog brains for a Plone query, without a permission check.

        Raises ``Unsupported`` if Typesense cannot evaluate all of the query.
        """
        result = TypesenseResult(self, query)
        self._load_before_changes(result)
        return LazyMap(BrainFactory(self), result, len(result), result.found)

    def _get_unsent_filter(self) -> str:
        """Hide documents that may show what has been retracted in the meantime."""
        unsent = list(get_unsent(self.catalog))
        return TypesenseFilterBuilder().not_equals("id", unsent).build() if unsent else ""

    def get_visible_filter(self) -> str:
        """Return the ``filter_by`` that only passes what the current user finds in Plone now."""
        self._send_changes()
        criteria = self._visible_criteria({}, {})
        filters = [
            get_index(self.catalog, name).get_ts_filter(name, value)
            for name, value in criteria.items()
        ]
        filters.append(self._get_unsent_filter())
        return " && ".join(f"({expression})" for expression in filters if expression)

    def _visible_criteria(self, query: dict, kw: dict) -> dict:
        """Return the criteria ``CatalogTool.searchResults`` adds for the current user.

        Like there, only a path in ``kw`` can show inactive content of a folder.
        """
        catalog = self.catalog
        show_inactive = query.get("show_inactive")
        if show_inactive is None:
            show_inactive = catalog.allow_inactive(kw)
        user = getSecurityManager().getUser()
        criteria = {"allowedRolesAndUsers": catalog._listAllowedRolesAndUsers(user)}
        if not show_inactive:
            criteria["effectiveRange"] = DateTime()
        return criteria

    def search_results(self, request=None, check_perms=False, **kw):
        # Make sure any pending index tasks have been processed
        processQueue()

        catalog = self.catalog
        search_catalog = (
            catalog._old_searchResults if check_perms else catalog._old_unrestrictedSearchResults
        )
        query = {**request, **kw} if isinstance(request, dict) else dict(kw)
        for name in [name for name in query if name.startswith("sort-")]:
            query[name.replace("-", "_")] = query.pop(name)
        used = {*query, *as_list(query.get("sort_on"))}
        if check_perms:
            used |= {"allowedRolesAndUsers", "effectiveRange"}
        if (
            not (request is None or isinstance(request, dict))
            or not self.active
            or used.isdisjoint(utils.get_ts_only_indexes())
        ):
            return search_catalog(request, **kw)

        try:
            if check_perms:
                query.pop("allowedRolesAndUsers_range", None)
                query.update(self._visible_criteria(query, kw))
            return self.search(query)
        except Unsupported as reason:
            log.debug("portal_catalog has to evaluate %r: %s", query, reason)
        except (ParseError, QueryError):
            raise
        except Exception as error:  # NOQA W0703
            if self.raise_search_exception:
                raise
            has_been_logged = isinstance(error, TypesenseUnavailable)
            log.error("Error running query: %r", query, exc_info=not has_been_logged)
        return search_catalog(request, **kw)

    # -- what the replaced indexes of portal_catalog ask for

    def _export(self, filter_by: str, fields: list) -> Iterator[dict]:
        """Yield all documents that match a filter without word starts.

        An export is faster than a search, but it only looks at four words with the same start.
        """
        self._send_changes()
        connector = self.connector
        params = {"include_fields": ",".join(fields)}
        if filter_by:
            params["filter_by"] = filter_by
        with connector.request() as client:
            documents = client.collections[connector.collection_base_name].documents
            exported = documents.export(params)
        yield from decode_export(exported)

    def _search_all(self, params: dict) -> Iterator[dict]:
        search = {**params, "limit": MAX_PAGE_SIZE, "include_fields": "path"}
        first = self._run([search])[0]
        yield from (hit["document"] for hit in first["hits"])
        offsets = range(MAX_PAGE_SIZE, first["found"], MAX_PAGE_SIZE)
        for start in range(0, len(offsets), MAX_SEARCHES):
            batch = offsets[start : start + MAX_SEARCHES]
            for page in self._run([{**search, "offset": offset} for offset in batch]):
                yield from (hit["document"] for hit in page["hits"])

    def _with_records(self, documents: Iterable[dict]) -> Iterator[tuple]:
        """Yield the up-to-date documents of portal_catalog, together with their record id."""
        # Documents that Typesense rejects now are outdated as well.
        self._send_changes()
        records = self.catalog._catalog.uids
        outdated = set(chain.from_iterable(get_unsent(self.catalog).values()))
        for document in documents:
            record = records.get(document.get("path"))
            if record is not None and document["path"] not in outdated:
                yield record, document

    def find_records(self, name: str, value) -> list:
        """Return the record ids that match a query of one index, the best matches first."""
        index = get_index(self.catalog, name)
        try:
            params = index.get_ts_query(name, value)
        except Unsupported as reason:
            log.info("Loading all values of %s for a query: %s", name, reason)
            documents = self._with_records(self._export("", ["path", index.field]))
            filled = index.get_filled_index(documents)
            return list(filled.query_index(index.get_record(name, value)))
        return self.run_record_search(params, is_text=not index.filter_query)

    def run_record_search(self, params: dict, is_text: bool) -> list:
        """Return the record ids a search finds, the best matches of a text search first."""
        if is_text:
            documents = self._search_all({"q": "*", "query_by": "Title", **params})
        else:
            documents = self._export(params["filter_by"], ["path"])
        return [record for record, _document in self._with_records(documents)]

    def get_sort_values(self, name: str) -> dict:
        """Return the sort value of every record that has one."""
        index = get_index(self.catalog, name)
        try:
            field, condition = index.get_sort(name)
        except Unsupported:
            field, condition = index.field, ""
        documents = self._with_records(self._export(condition, ["path", field]))
        return {record: document[field] for record, document in documents if field in document}

    def count_values(self, name: str) -> dict:
        """Return how many documents have each value of an index."""
        index = get_index(self.catalog, name)
        if index.has_facet:
            counts = self._count_keys(name)
            # Another thread can forget them at any time.
            known = _VALUES.copy()
            values = {key: known[key] for key in counts.keys() & known.keys()}
            unknown = counts.keys() - values.keys()
            if len(unknown) <= MAX_SEARCHES:
                values |= self._look_up_values(index, unknown)
                _remember_values(values)
                return {values[key]: count for key, count in counts.items() if key in values}
        counts = Counter()
        for _record, document in self._with_records(self._export("", ["path", index.field])):
            counts.update(_values_of(document, index.field))
        _remember_values({exact_key(value): value for value in counts})
        return dict(counts)

    def _count_keys(self, name: str) -> dict:
        response = self._run([
            {
                "q": "*",
                "query_by": "Title",
                "limit": 0,
                "facet_by": EXACT_PREFIX + name,
                "facet_strategy": "exhaustive",
                "max_facet_values": MAX_FACET_VALUES,
            }
        ])[0]
        entries = response["facet_counts"][0]["counts"]
        return {int(entry["value"]): entry["count"] for entry in entries}

    def _look_up_values(self, index, keys: Iterable[int]) -> dict:
        """Return the values of these keys, and maybe of others."""
        if not keys:
            return {}
        search = {"q": "*", "query_by": "Title", "limit": 1, "include_fields": index.field}
        exact = EXACT_PREFIX + index.index.id
        searches = [{**search, "filter_by": f"{exact}:={key}"} for key in keys]
        return {
            exact_key(value): value
            for response in self._run(searches)
            for hit in response["hits"]
            for value in _values_of(hit["document"], index.field)
        }
