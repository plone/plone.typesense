"""Bulk operations over the whole collection: rebuild, and drift repair.

The browser views and the REST services both need these, and used to carry
three near-identical copies between them.  Everything here works in batches of
``index_batch_size`` and takes a transaction savepoint between batches, so a
site with more content than memory still finishes.  A rebuild additionally
streams the ids it is walking and gives the ZODB cache back after each batch,
because on a large site both are the difference between finishing and being
killed.
"""

from itertools import islice
from plone import api
from zope.component import getUtility
from ZTUtils.Lazy import LazyMap

import json
import transaction

from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.queueprocessor import document_id
from plone.typesense.queueprocessor import IndexProcessor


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


def all_brains():
    """Return every record of portal_catalog, whoever may see it.

    It reads the records instead of searching, because a search can need Typesense.
    """
    catalog = api.portal.get_tool("portal_catalog")._catalog
    return LazyMap(catalog.__getitem__, list(catalog.data.keys()))


def catalog_documents(brains=None):
    """Yield the Typesense document id and the path of every catalogued object."""
    for brain in all_brains() if brains is None else brains:
        path = brain.getPath()
        yield document_id(brain.portal_type, brain.UID or None, path), path


def typesense_uids(connector=None):
    """The document ids currently stored in the Typesense collection."""
    connector = connector or get_connector()
    documents = connector.get_client().collections[connector.collection_base_name].documents
    exported = documents.export({"include_fields": "id"})
    return {json.loads(line)["id"] for line in exported.splitlines()}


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


def index_documents(documents, connector=None, collection=None):
    """Index pairs of a document id and a path in batches, return how many succeeded."""
    connector = connector or get_connector()
    processor = IndexProcessor()
    portal = api.portal.get()
    documents = iter(documents)
    indexed = 0
    while pairs := list(islice(documents, get_index_batch_size())):
        batch = []
        for uid, path in pairs:
            try:
                data = processor.get_data(uid, obj=portal.unrestrictedTraverse(path, None))
            except Exception:  # NOQA W0703 - one bad object must not abandon the rest
                log.exception("Could not read the values of %s.", path)
                continue
            if data:
                batch.append({**data, "id": uid})
        try:
            indexed += len(batch) - len(connector.index(batch, collection))
        except Exception:  # NOQA W0703 - nor must one bad batch
            log.exception("Could not index a batch of %d documents.", len(batch))
        transaction.savepoint(optimistic=True)
        release_memory()
    return indexed


def reindex_site(connector=None, clear=False):
    """Send every catalogued object to Typesense.

    :param clear: fill a new collection and use it instead of the old one, so documents for
        content that no longer exists cannot survive.  Searches use the old one until then.
    :returns: a result dict for the views and services to render.
    """
    connector = connector or get_connector()
    collection = connector.create_collection() if clear else None
    # The brains are a lazy catalog result: len() is the size of the result
    # set, not the cost of reading it, so the count is free and the ids are
    # still streamed batch by batch.
    brains = all_brains()
    total = len(brains)
    indexed = index_documents(catalog_documents(brains), connector, collection)
    if collection:
        if total and not indexed:
            raise TypesenseError("Typesense accepted no document, the old collection stays in use.")
        connector.use_collection(collection)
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
    in_catalog = dict(catalog_documents())
    in_typesense = typesense_uids(connector=connector)

    missing = {uid: path for uid, path in in_catalog.items() if uid not in in_typesense}
    orphans = in_typesense - in_catalog.keys()

    indexed = index_documents(missing.items(), connector=connector)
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
