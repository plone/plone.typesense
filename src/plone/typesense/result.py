"""Turn a Typesense search response into Plone catalog brains.

A Typesense response looks like::

    {"found": 12, "page": 1, "hits": [{"document": {...}, "highlights": [...]}]}

Metadata stays in the ZODB catalog, so a hit is resolved back to a real
``AbstractCatalogBrain`` by its path whenever possible; ``TypesenseBrain`` is
the fallback for documents the catalog no longer knows about.
"""

from Acquisition import aq_base
from Acquisition import aq_get
from Acquisition import aq_parent
from math import ceil
from plone.typesense import _
from plone.typesense import interfaces
from plone.typesense import log
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.utils import get_brain_from_path
from Products.ZCatalog.CatalogBrains import AbstractCatalogBrain
from Products.ZCatalog.interfaces import ICatalogBrain
from typing import Union
from zope.component import queryMultiAdapter
from zope.globalrequest import getRequest
from zope.interface import implementer
from ZPublisher.BaseRequest import RequestContainer


#: Typesense returns at most this many hits per request.
MAX_PAGE_SIZE = 250


@implementer(ICatalogBrain)
class TypesenseBrain:
    """A Brain containing only information indexed in Typesense."""

    def __init__(self, record: dict, catalog):
        self._record = record
        self._catalog = catalog

    def has_key(self, key):
        return key in self._record

    def __contains__(self, name):
        return name in self._record

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._record:
            raise AttributeError(
                f"'TypesenseBrain' object has no attribute '{name}'"
            )
        return self._record[name]

    def getPath(self):
        """Get the physical path for this record"""
        return self._record.get("path", "")

    def getURL(self, relative=0):
        """Generate a URL for this record"""
        request = getRequest()
        return request.physicalPathToURL(self.getPath(), relative)

    def getObject(self, REQUEST=None):
        path = self.getPath().split("/")
        if not path:
            return None
        parent = aq_parent(self._catalog)
        if aq_get(parent, "REQUEST", None) is None:
            request = getRequest()
            if request is not None:
                # path should be absolute, starting at the physical root
                parent = self.getPhysicalRoot()
                request_container = RequestContainer(REQUEST=request)
                parent = aq_base(parent).__of__(request_container)
        if len(path) > 1:
            parent = parent.unrestrictedTraverse(path[:-1])

        return parent.restrictedTraverse(path[-1])

    def getRID(self) -> int:
        """Return the record ID for this object."""
        return -1


def _document_of(hit):
    """A Typesense hit wraps the stored document; older code passed it bare."""
    if isinstance(hit, dict) and "document" in hit:
        return hit["document"] or {}
    return hit or {}


def _snippets(hit):
    """Return the highlighted SearchableText fragments of a hit, if any."""
    highlights = hit.get("highlights") or hit.get("highlight") or []
    if isinstance(highlights, dict):
        parts = highlights.get("SearchableText") or []
        # The parts of a long text that do not match are listed as well.
        highlights = [
            part
            for part in (parts if isinstance(parts, list) else [parts])
            if part.get("matched_tokens", True)
        ]
    fragments = []
    for entry in highlights:
        if not isinstance(entry, dict) or entry.get("field") not in (None, "SearchableText"):
            continue
        fragments += entry.get("snippets") or filter(None, [entry.get("snippet")])
    return fragments


def _check_catalog(manager, catalog):
    if aq_base(manager.catalog) is not aq_base(catalog):
        raise TypesenseError(_("Unexpected Typesense collection."))


def BrainFactory(manager):
    catalog = manager.catalog
    zcatalog = catalog._catalog
    highlight = manager.highlight
    highlight_threshold = manager.highlight_threshold

    def factory(hit: dict) -> Union[AbstractCatalogBrain, TypesenseBrain, None]:
        document = _document_of(hit)
        path = document.get("path")
        if isinstance(path, (list, tuple, set)):
            path = next(iter(path), None)
        if not path:
            log.warning("Typesense hit without a path, skipping: %r", document)
            return None

        brain = get_brain_from_path(zcatalog, path)
        if brain is None:
            # The catalog does not know this path any more; serve what
            # Typesense has rather than dropping the result.
            _check_catalog(manager, catalog)
            brain = TypesenseBrain(manager.get_document(document), catalog)

        if highlight:
            fragments = _snippets(hit)
            if fragments:
                kept = []
                length = 0
                for idx, fragment in enumerate(fragments):
                    length += len(fragment)
                    if idx > 0 and length > highlight_threshold:
                        break
                    kept.append(fragment)
                _set_description(brain, " ... ".join(kept))
        return brain

    return factory


def _set_description(brain, description):
    """Replace a brain's Description with a highlighted snippet.

    Catalog brains are Record instances, not mappings, so this is an attribute
    assignment and it can legitimately fail; a missing snippet is not worth
    losing the result over.
    """
    try:
        brain.Description = description
    except Exception:  # NOQA W0703
        log.debug("Could not attach a highlight snippet to %r", brain)


class TypesenseResult:
    """The hits of a search, loaded in pages when they are accessed.

    ``found`` counts all matches.  Like in ZCatalog, ``b_start`` with ``b_size`` or
    ``sort_limit`` restrict the sequence itself.
    """

    def __init__(self, manager, query):
        self.manager = manager
        self.catalog = manager.catalog
        self.start = max(int(query.get("b_start") or 0), 0)
        size = query.get("b_size")
        limit = int(query.get("sort_limit") or 0) or None if size is None else int(size)
        if limit is None:
            self.start = 0
        self.page_size = min(limit or manager.bulk_size or 50, MAX_PAGE_SIZE)
        assembler = self._assembler(manager)
        criteria, sort = assembler.normalize(query)
        self.query = assembler(criteria)
        self.sort = sort or self.query.pop("sort_by", "")
        self.query.pop("sort_by", None)
        self.pages = {}
        first = self._load_pages([0])[0]
        self.found = first.get("found", 0)
        available = max(self.found - self.start, 0)
        self.count = available if limit is None else min(available, limit)

    @staticmethod
    def _assembler(manager):
        from plone.typesense.query import TypesenseQueryAssembler

        request = getRequest()
        if request is not None:
            assembler = queryMultiAdapter(
                (request, manager), interfaces.IQueryAssembler
            )
            if assembler is not None:
                return assembler
        # Outside a request (upgrade steps, scripts) there is nothing to adapt.
        return TypesenseQueryAssembler(request, manager)

    def _load_pages(self, numbers):
        _check_catalog(self.manager, self.catalog)
        starts = [self.start + number * self.page_size for number in numbers]
        results = self.manager.load_pages(self.query, self.sort, starts, self.page_size)
        self.pages |= {n: result.get("hits", []) for n, result in zip(numbers, results)}
        return results

    @property
    def is_complete(self):
        return len(self.pages) * self.page_size >= self.count

    def load_all_pages(self):
        numbers = range(ceil(self.count / self.page_size))
        self._load_pages([number for number in numbers if number not in self.pages])

    def __len__(self):
        return self.count

    def __iter__(self):
        for position in range(self.count):
            yield self[position]

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self[position] for position in range(*key.indices(self.count))]
        position = key if key >= 0 else self.count + key
        if not 0 <= position < self.count:
            raise IndexError(key)
        number, offset = divmod(position, self.page_size)
        if number not in self.pages:
            self._load_pages([number])
        page = self.pages[number]
        if offset >= len(page):
            raise IndexError(key)
        return page[offset]
