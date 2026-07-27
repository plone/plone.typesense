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
from plone.typesense import interfaces
from plone.typesense import log
from plone.typesense.utils import get_brain_from_path
from Products.ZCatalog.CatalogBrains import AbstractCatalogBrain
from Products.ZCatalog.interfaces import ICatalogBrain
from typing import Union
from zope.component import queryMultiAdapter
from zope.globalrequest import getRequest
from zope.interface import implementer
from ZPublisher.BaseRequest import RequestContainer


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
    highlights = hit.get("highlight") or hit.get("highlights") or []
    fragments = []
    if isinstance(highlights, dict):
        entry = highlights.get("SearchableText") or {}
        snippets = entry.get("snippets") or []
        if not snippets and entry.get("snippet"):
            snippets = [entry["snippet"]]
        fragments.extend(snippets)
    else:
        for entry in highlights:
            if not isinstance(entry, dict):
                continue
            if entry.get("field") not in (None, "SearchableText"):
                continue
            fragments.extend(entry.get("snippets") or [])
            if not entry.get("snippets") and entry.get("snippet"):
                fragments.append(entry["snippet"])
    return fragments


def BrainFactory(manager):
    def factory(hit: dict) -> Union[AbstractCatalogBrain, TypesenseBrain, None]:
        catalog = manager.catalog
        zcatalog = catalog._catalog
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
            brain = TypesenseBrain(record=document, catalog=catalog)

        if manager.highlight:
            fragments = _snippets(hit)
            if fragments:
                kept = []
                length = 0
                for idx, fragment in enumerate(fragments):
                    length += len(fragment)
                    if idx > 0 and length > manager.highlight_threshold:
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
    """Lazily paged access to a Typesense result set.

    Results are cached in buckets of ``bulk_size`` keyed by the index the
    bucket starts at, so callers can skip around without fetching everything.
    """

    def __init__(self, manager, query, **query_params):
        assert "sort" not in query_params
        assert "start" not in query_params
        self.manager = manager
        self.bulk_size = manager.bulk_size or 50
        qassembler = self._assembler(manager)
        dquery, self.sort = qassembler.normalize(query)
        self.query = qassembler(dquery)

        result = manager._search(self.query, sort=self.sort, **query_params)
        self.results = {0: result.get("hits", [])}
        self.count = result.get("found", 0)
        self.query_params = query_params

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

    def __len__(self):
        return self.count

    def __iter__(self):
        for i in range(self.count):
            yield self[i]

    def __getitem__(self, key):
        """
        Lazy loading TS results with negative index support.
        We store the results in buckets of what the bulk size is.
        This is so you can skip around in the indexes without needing
        to load all the data.
        Example(all zero based indexing here remember):
            (525 results with bulk size 50)
            - self[0]: 0 bucket, 0 item
            - self[10]: 0 bucket, 10 item
            - self[50]: 50 bucket: 0 item
            - self[55]: 50 bucket: 5 item
            - self[352]: 350 bucket: 2 item
            - self[-1]: 500 bucket: 24 item
        """
        bulk_size = self.bulk_size
        count = self.count
        if isinstance(key, slice):
            start, stop, step = key.indices(count)
            return [self[i] for i in range(start, stop, step)]
        if key + 1 > count:
            raise IndexError
        if key < 0 and abs(key) > count:
            raise IndexError
        # Work in absolute terms: a negative index is just an offset from the
        # end, and the bucket it lands in follows from that.
        absolute = key if key >= 0 else count + key
        result_key = (absolute // bulk_size) * bulk_size
        result_index = absolute % bulk_size

        if result_key not in self.results:
            self.results[result_key] = self.manager._search(
                self.query, sort=self.sort, start=result_key, **self.query_params
            ).get("hits", [])
        bucket = self.results[result_key]
        if result_index >= len(bucket):
            raise IndexError(key)
        return bucket[result_index]
