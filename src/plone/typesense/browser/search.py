"""Custom search view to prevent Plone from mangling search terms.

Plone's default @@search view modifies query strings in ways that are
incompatible with Typesense (e.g., appending wildcards, splitting on
whitespace, lowercasing).  This view intercepts the search request and
passes the raw query text directly to the Typesense manager.
"""

from plone import api
from Products.Five.browser import BrowserView


class TypesenseSearchView(BrowserView):
    """Browser view that provides a clean search endpoint for Typesense.

    Usage:
        @@typesense-search?SearchableText=my+query&portal_type=Document

    This view:
    1. Reads search parameters from the request without Plone's
       query mangling (no wildcard injection, no term splitting).
       It only takes the indexes of portal_catalog, sorting and batching.
    2. Passes them through the TypesenseManager.search() pipeline.
    3. Returns results as a standard Plone lazy catalog result set,
       compatible with existing search templates.
    """

    #: Sorting and batching.
    _meta_params = frozenset({
        "b_start", "b_size", "sort_on", "sort_order", "sort_limit",
    })

    #: Plone decides what a visitor finds, ``show_inactive`` is only for trusted code.
    _security_criteria = frozenset({"allowedRolesAndUsers", "effectiveRange"})

    def __call__(self):
        """Execute search and return results via the template."""
        results = self.results()
        # If a template is registered, render it; otherwise return
        # the results object for use by AJAX / REST callers.
        if hasattr(self, "index"):
            return self.index()
        return results

    def results(self):
        """Run the search and return a lazy result set."""
        query = self._build_query()
        if not query:
            return []

        # The catalog only returns what the user may see, the manager would return everything.
        catalog = api.portal.get_tool("portal_catalog")
        return catalog.searchResults(**query)

    def _build_query(self):
        """Build a clean query dict from the request.

        Preserves the raw SearchableText without mangling.
        """
        indexes = {*api.portal.get_tool("portal_catalog").indexes()} - self._security_criteria
        query = {}
        for key, value in self.request.form.items():
            # ZCatalog also reads the options of an index from keys such as "created_range".
            is_criterion = key in indexes or key.rpartition("_")[0] in indexes
            if value and (is_criterion or key in self._meta_params):
                query[key] = value
        return query

    @property
    def search_term(self):
        """The raw search term for display in templates."""
        return self.request.form.get("SearchableText", "")

    @property
    def batch_size(self):
        """Number of results per page."""
        try:
            return int(self.request.form.get("b_size", 20))
        except (TypeError, ValueError):
            return 20

    @property
    def batch_start(self):
        """Starting index for pagination."""
        try:
            return int(self.request.form.get("b_start", 0))
        except (TypeError, ValueError):
            return 0
