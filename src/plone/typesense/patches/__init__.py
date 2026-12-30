"""Monkey patches for Plone CatalogTool to route queries and indexing to Typesense.

These patches intercept catalog search and indexing methods and route them to
Typesense when it's active, falling back to the original Plone catalog when inactive.
Also patches moveObjectsByDelta to reindex positions in Typesense when
content is reordered.
"""
from Acquisition import aq_base
from plone.indexer.interfaces import IIndexableObjectWrapper
from plone.typesense import log
from plone.typesense import maintenance
from plone.typesense.exposed_fields import check_private_fields
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.manager import TypesenseManager
from plone.typesense.queueprocessor import belongs_to_site, document_id, owning_site
from Products.CMFCore.indexing import processQueue
from ZODB.POSException import ConflictError
from zope.component import queryUtility
from zope.component.hooks import getSite, site


def safeSearchResults(self, REQUEST=None, **kw):
    """Patched searchResults that routes to Typesense when active.

    This replaces CatalogTool.searchResults() and CatalogTool.__call__().
    When Typesense is active, queries are routed to TypesenseManager.
    When inactive, uses the original Plone catalog implementation.

    @param self: CatalogTool instance
    @param REQUEST: Optional request object or query dict
    @param kw: Query parameters
    @return: Search results (LazyMap of brains)
    """
    manager = TypesenseManager()
    active = manager.active

    log.debug(f"safeSearchResults called, active={active}")

    if active:
        # Route to Typesense
        return manager.search_results(REQUEST, check_perms=True, **kw)
    else:
        # Fall back to original Plone catalog
        return self._old_searchResults(REQUEST, **kw)


def unrestrictedSearchResults(self, REQUEST=None, **kw):
    """Patched unrestrictedSearchResults that routes to Typesense when active.

    This replaces CatalogTool.unrestrictedSearchResults().
    Similar to safeSearchResults but without permission checks.

    @param self: CatalogTool instance
    @param REQUEST: Optional request object or query dict
    @param kw: Query parameters
    @return: Search results (LazyMap of brains)
    """
    manager = TypesenseManager()
    active = manager.active

    log.debug(f"unrestrictedSearchResults called, active={active}")

    if active:
        # Route to Typesense (no permission checks)
        return manager.search_results(REQUEST, check_perms=False, **kw)
    else:
        # Fall back to original Plone catalog
        return self._old_unrestrictedSearchResults(REQUEST, **kw)


def _get_processor(catalog):
    """Return what sends changes to Typesense, or None if this catalog is none of its business."""
    processor = queryUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
    if (
        processor is None
        or catalog.getId() != "portal_catalog"
        or not processor.active
        or not belongs_to_site(catalog)
    ):
        return None
    return processor


def _dispatch_in_site(operation, obj, *args, **kwargs):
    # CMFCore looks up portal_catalog in the active site, not on the queued object.
    portal = owning_site(obj)
    if portal is None or aq_base(portal) is aq_base(owning_site(getSite())):
        return operation(obj, *args, **kwargs)
    with site(portal):
        return operation(obj, *args, **kwargs)


def index(self, obj, attributes=None):
    return _dispatch_in_site(self._old_index, obj, attributes)


def reindex(self, obj, attributes=None, update_metadata=1):
    return _dispatch_in_site(self._old_reindex, obj, attributes, update_metadata)


def unindex(self, obj):
    return _dispatch_in_site(self._old_unindex, obj)


def catalog_object(self, object, uid=None, idxs=None, update_metadata=1, pghandler=None):
    """Index in portal_catalog and queue the same for Typesense.

    All changes of portal_catalog end up here, also those that do not use the queue of CMFCore,
    such as ``reindexIndex`` and ``refreshCatalog``.
    """
    self._old_catalog_object(object, uid, idxs, update_metadata, pghandler=pghandler)
    try:
        processor = _get_processor(self)
        if processor is not None:
            content = (
                object._getWrappedObject() if IIndexableObjectWrapper.providedBy(object) else object
            )
            processor.index(content, idxs)
    except ConflictError:
        raise
    except Exception:  # NOQA W0703 - the content has to be saved anyway
        log.exception("Could not collect the values of %r for Typesense.", object)


def uncatalog_object(self, uid, *args, **kwargs):
    """Remove from portal_catalog and queue the removal of the document."""
    processor = _get_processor(self)
    record = self._catalog.uids.get(uid) if processor is not None else None
    if record is None:
        return self._old_uncatalog_object(uid, *args, **kwargs)
    metadata = self._catalog.getMetadataForRID(record)
    document = document_id(metadata.get("portal_type"), metadata.get("UID") or None, uid)
    # The record can be a leftover of moved content, which has the same document as before.
    records = getattr(aq_base(self._catalog.indexes.get("UID")), "_index", {})
    is_leftover = records.get(document, record) != record
    result = self._old_uncatalog_object(uid, *args, **kwargs)
    if not is_leftover:
        processor.unindex(document, uid)
    return result


def clearFindAndRebuild(self):
    """Fill portal_catalog again, and then a new collection that takes the place of the old one."""
    processor = _get_processor(self)
    if processor is None:
        return self._old_clearFindAndRebuild()
    # Otherwise this would only be logged below, and Typesense would keep the values.
    check_private_fields()
    with maintenance.latest_catalog() as before:
        with processor.paused():
            result = self._old_clearFindAndRebuild()
            processQueue()
        try:
            maintenance.reindex_site(before=before)
        except Exception:  # NOQA W0703 - the documents of the old collection are still right
            log.exception("Typesense keeps the old collection.")
    return result


def manage_catalogClear(self, *args, **kwargs):
    """Remove everything from portal_catalog and from Typesense."""
    processor = _get_processor(self)
    if processor is not None:
        for document, path in maintenance.catalog_documents():
            processor.unindex(document, path)
    return self._old_manage_catalogClear(*args, **kwargs)


def moveObjectsByDelta(self, ids, delta, subset_ids=None,
                       suppress_events=False):
    """Patched moveObjectsByDelta to reindex positions in Typesense.

    When content is reordered in a folder, the getObjPositionInParent
    index needs to be updated in Typesense for all affected objects.
    This patch calls the original method first, then queues reindex
    operations for the moved objects.

    @param self: OrderedContainer/Folder instance
    @param ids: List of object ids to move
    @param delta: Number of positions to move (positive=down, negative=up)
    @param subset_ids: Optional subset of ids to consider for ordering
    @param suppress_events: If True, don't fire events
    @return: Result from original moveObjectsByDelta
    """
    # Call original method first
    result = self._old_moveObjectsByDelta(
        ids, delta, subset_ids=subset_ids,
        suppress_events=suppress_events
    )

    # Queue reindex for affected objects in Typesense
    try:
        manager = TypesenseManager()
        if not manager.active:
            return result

        from Products.CMFCore.indexing import getQueue

        queue = getQueue()

        if isinstance(ids, str):
            ids = [ids]

        for obj_id in ids:
            obj = self.get(obj_id)
            if obj is not None:
                log.debug(
                    f"moveObjectsByDelta: queueing reindex for "
                    f"{obj_id} (getObjPositionInParent)"
                )
                queue.reindex(obj, ["getObjPositionInParent"])

    except Exception as exc:
        log.warning(
            f"Failed to queue Typesense reindex after moveObjectsByDelta: "
            f"{exc}"
        )

    return result
