from Products.CMFCore.indexing import processQueue
from zope.component import getUtility
from zope.interface import implementer
from ZTUtils.Lazy import LazyMap
from plone.typesense import interfaces, utils
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.result import BrainFactory, TypesenseResult
from DateTime import DateTime
from Products.CMFPlone.CatalogTool import CatalogTool
from plone import api
from Products.CMFCore.utils import _checkPermission
from Products.CMFCore.permissions import AccessInactivePortalContent
from plone.typesense import log


#: Typesense rejects a search asking for more than this per page.
MAX_PER_PAGE = 250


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
        return bool(self._setting("enabled", False))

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

    def _get_highlight_params(self) -> dict:
        """The highlighting parameters to add to a search, if it is enabled."""
        if not self.highlight:
            return {}
        return {
            "highlight_start_tag": self.highlight_start_tag,
            "highlight_end_tag": self.highlight_end_tag,
            "highlight_fields": ",".join(self.highlight_fields),
        }

    @property
    def connector(self):
        return getUtility(ITypesenseConnector)

    def _search(self, query: dict, sort=None, start=0, **query_params) -> dict:
        """Run one Typesense search and return the raw response.

        ``query`` is what the QueryAssembler produced (``q``, ``query_by``,
        ``filter_by``); pagination is expressed as a page number over
        ``bulk_size``, because that is the unit TypesenseResult caches in.
        """
        connector = self.connector
        client = connector.get_client()
        params = dict(query)
        params.update(query_params)
        if sort:
            params["sort_by"] = sort
        # Typesense refuses per_page above 250.
        per_page = max(1, min(int(self.bulk_size or 50), MAX_PER_PAGE))
        params["per_page"] = per_page
        params["page"] = int(start // per_page) + 1
        for key, value in self._get_highlight_params().items():
            params.setdefault(key, value)
        log.debug("Typesense search: %r", params)
        return client.collections[connector.collection_base_name].documents.search(
            params
        )

    def search(self, query: dict, factory=None, **query_params) -> LazyMap:
        """
        @param query: The Plone query
        @param factory: The factory that maps each typesense search result.
            By default, get the plone catalog brain.
        @param query_params: Parameters to pass to the search method
            'stored_fields': the list of fields to get from stored source
        """
        factory = BrainFactory(self)
        result = TypesenseResult(self, query, **query_params)
        return LazyMap(factory, result, result.count)

    def search_results(self, request=None, check_perms=False, **kw):
        # Make sure any pending index tasks have been processed
        processQueue()

        # The query can arrive either as a dict in `request` or as keywords,
        # so merge both before deciding where it has to go.
        query = request.copy() if isinstance(request, dict) else {}
        query.update(kw)

        if not (self.active and utils.get_ts_only_indexes().intersection(query)):
            method = (
                self.catalog._old_searchResults
                if check_perms
                else self.catalog._old_unrestrictedSearchResults
            )
            return method(request, **kw)

        if check_perms:
            show_inactive = query.get("show_inactive", False)
            if isinstance(request, dict) and not show_inactive:
                show_inactive = "show_inactive" in request

            user = api.user.get_current()
            query["allowedRolesAndUsers"] = self.catalog._listAllowedRolesAndUsers(user)

            if not show_inactive and not _checkPermission(
                AccessInactivePortalContent, self.catalog
            ):
                query["effectiveRange"] = DateTime()
        orig_query = query.copy()
        log.debug(f"Running query: {orig_query}")
        try:
            return self.search(query)
        except Exception:  # NOQA W0703
            if self.raise_search_exception is True:
                raise
            log.error(f"Error running Query: {orig_query}", exc_info=True)
            return self.catalog._old_searchResults(request, **kw)
