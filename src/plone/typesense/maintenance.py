"""Bulk operations over the whole collection: rebuild, and drift repair.

The browser views and the REST services both need these, and used to carry
three near-identical copies between them.  Everything here works in batches of
``index_batch_size`` and takes a transaction savepoint between batches, so a
site with more content than memory still finishes.  A rebuild additionally
streams the ids it is walking and gives the ZODB cache back after each batch,
because on a large site both are the difference between finishing and being
killed.
"""

import transaction
from plone import api
from zope.component import getUtility

from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.queueprocessor import document_id


#: Typesense refuses to return more than this many documents per search page.
SEARCH_PAGE_SIZE = 250


def get_connector():
    return getUtility(ITypesenseConnector)


#: Documents per bulk import request when nothing is configured.
DEFAULT_INDEX_BATCH_SIZE = 100


def _setting(name):
    """One control panel record, or None if it is not there."""
    try:
        return api.portal.get_registry_record(
            f"plone.typesense.typesense_controlpanel.{name}"
        )
    except (KeyError, api.exc.InvalidParameterError):
        return None


def get_index_batch_size(default=DEFAULT_INDEX_BATCH_SIZE):
    """How many documents go into one bulk import request.

    Deliberately not ``bulk_size``, which the two used to share: that is the
    size of a search page, and the two settings want opposite things.  A
    larger search page makes every search transfer documents nobody asked
    for -- tests/test_search_request_count.py measures exactly that -- while
    a larger import batch means fewer round trips across the whole site,
    which is what decides how long a full reindex takes.

    ``bulk_size`` is still read as a fallback, so a site running this code
    without having run the upgrade step keeps the batch size it had.
    """
    return _setting("index_batch_size") or _setting("bulk_size") or default


def catalog_search(**query):
    """Search the ZODB catalog directly, never Typesense.

    ``_old_searchResults`` is the unpatched method; falling back to
    ``searchResults`` covers the case where the patches are not loaded.
    ZCatalog returns nothing for an empty query, so callers pass a path.
    """
    catalog = api.portal.get_tool("portal_catalog")
    search = getattr(catalog, "_old_searchResults", catalog.searchResults)
    return search(**query)


def all_brains():
    """Every catalogued object in the site."""
    portal_path = "/".join(api.portal.get().getPhysicalPath())
    return catalog_search(path=portal_path)


def iter_catalog_uids(brains=None):
    """Stream the Typesense document ids the ZODB catalog accounts for.

    Not simply the UIDs: the site root is indexed under a fixed id, so
    comparing raw UIDs would report it as both missing and orphaned on every
    single run.

    A rebuild only walks this once, so it streams rather than collecting: on
    a site with a hundred thousand objects, building the whole set first
    costs memory that buys nothing and delays the first batch until the
    entire catalog has been read.
    """
    for brain in all_brains() if brains is None else brains:
        if brain.UID:
            yield document_id(brain.portal_type, brain.UID)


def catalog_uids():
    """The same ids as a set, for the callers that have to diff them.

    ``synchronize`` compares both sides, which needs the whole set on each;
    there is no streaming version of a set difference.  Everything that only
    walks the ids once should use ``iter_catalog_uids``.
    """
    return set(iter_catalog_uids())


def typesense_uids(connector=None):
    """The document ids currently stored in the Typesense collection."""
    connector = connector or get_connector()
    client = connector.get_client()
    collection = connector.collection_base_name
    uids = set()
    page = 1
    while True:
        results = client.collections[collection].documents.search(
            {
                "q": "*",
                "query_by": "SearchableText",
                "per_page": SEARCH_PAGE_SIZE,
                "page": page,
                "include_fields": "id",
            }
        )
        hits = results.get("hits", [])
        if not hits:
            break
        for hit in hits:
            doc_id = (hit.get("document") or {}).get("id")
            if doc_id:
                uids.add(doc_id)
        if page * SEARCH_PAGE_SIZE >= results.get("found", 0):
            break
        page += 1
    return uids


def release_memory():
    """Let go of the objects the last batch loaded.

    A savepoint keeps the transaction going but does not shrink the ZODB
    object cache, and a rebuild touches every object in the site: without
    this the cache grows for the whole run.  ``cacheGC`` deactivates what is
    no longer referenced, which is everything from the batch that has just
    been sent.
    """
    try:
        connection = api.portal.get()._p_jar
    except Exception:  # NOQA W0703 - no site, or no connection: nothing to free
        return
    if connection is not None:
        connection.cacheGC()


def index_uids(uids, connector=None):
    """Extract and send the documents for ``uids``. Returns the count sent.

    ``uids`` is only iterated once, so a generator is as welcome as a set —
    which is what keeps a full rebuild from having to hold every id at once.
    """
    from plone.typesense.queueprocessor import IndexProcessor

    connector = connector or get_connector()

    processor = IndexProcessor()
    batch_size = get_index_batch_size()

    indexed = 0
    batch = []

    def flush():
        nonlocal indexed, batch
        if not batch:
            return
        try:
            connector.index(batch)
            indexed += len(batch)
        except Exception as exc:  # NOQA W0703
            # One bad batch must not abandon the rest of the site.
            log.error("Error indexing a batch of %d documents: %s", len(batch), exc)
        batch = []
        transaction.savepoint(optimistic=True)
        release_memory()

    for uid in uids:
        try:
            data = processor.get_data(uid)
        except Exception as exc:  # NOQA W0703
            log.warning("Could not extract index data for UID %s: %s", uid, exc)
            continue
        if not data:
            continue
        data["id"] = uid
        batch.append(data)
        if len(batch) >= batch_size:
            flush()
    flush()
    return indexed


def reindex_site(connector=None, clear=False):
    """Send every catalogued object to Typesense.

    :param clear: drop and recreate the collection first, so documents for
        content that no longer exists cannot survive.
    :returns: a result dict for the views and services to render.
    """
    connector = connector or get_connector()
    if clear:
        log.info("Clearing the Typesense collection before a full reindex.")
        connector.clear()
    # The brains are a lazy catalog result: len() is the size of the result
    # set, not the cost of reading it, so the count is free and the ids are
    # still streamed batch by batch.
    brains = all_brains()
    total = len(brains)
    indexed = index_uids(iter_catalog_uids(brains), connector=connector)
    log.info(
        "Reindexed %d of %d catalogued objects into '%s'.",
        indexed,
        total,
        connector.collection_base_name,
    )
    return {
        "collection_name": connector.collection_base_name,
        "cleared": bool(clear),
        "catalog_count": total,
        "indexed": indexed,
    }


def synchronize(connector=None):
    """Repair drift between the ZODB catalog and the Typesense collection.

    Indexes what Plone has and Typesense does not, and deletes documents for
    content Plone no longer knows about.  Cheaper than a full reindex, which
    is the point: this is the routine that can be run on a schedule.
    """
    connector = connector or get_connector()
    in_catalog = catalog_uids()
    in_typesense = typesense_uids(connector=connector)

    missing = in_catalog - in_typesense
    orphans = in_typesense - in_catalog

    indexed = index_uids(missing, connector=connector) if missing else 0
    deleted = 0
    if orphans:
        log.info("Deleting %d orphan documents from Typesense.", len(orphans))
        try:
            connector.delete(sorted(orphans))
            deleted = len(orphans)
        except Exception as exc:  # NOQA W0703
            log.error("Could not delete orphan documents: %s", exc)

    results = {
        "catalog_count": len(in_catalog),
        "typesense_count": len(in_typesense),
        "missing": len(missing),
        "orphans": len(orphans),
        "indexed": indexed,
        "deleted": deleted,
    }
    log.info("Synchronization complete: %r", results)
    return results
