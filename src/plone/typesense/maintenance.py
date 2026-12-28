"""Bulk operations over the whole collection: rebuild, and drift repair.

The browser views and the REST services both need these, and used to carry
three near-identical copies between them.  Everything here works in batches of
``index_batch_size`` and takes a transaction savepoint between batches, so a
site with more content than memory still finishes.  A rebuild additionally
streams the ids it is walking and gives the ZODB cache back after each batch,
because on a large site both are the difference between finishing and being
killed.
"""

from contextlib import contextmanager
from itertools import islice
from plone import api
from plone.typesense import log
from plone.typesense.exposed_fields import check_private_fields
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.indexes import epoch
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.queueprocessor import document_id
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.queueprocessor import IndexProcessor
from Products.CMFCore.indexing import processQueue
from transaction import TransactionManager
from zope.component import getUtility
from ZTUtils.Lazy import LazyMap

import json
import transaction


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
    return {document["id"] for document in _export("id", connector)}


def _export(fields, connector=None):
    connector = connector or get_connector()
    documents = connector.get_client().collections[connector.collection_base_name].documents
    exported = documents.export({"include_fields": fields})
    return (json.loads(line) for line in exported.splitlines())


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
    """Index pairs of a document id and a path in batches, return how many succeeded.

    Content that cannot be read is left out.  If Typesense does not take a batch, the error goes
    to the caller: a collection with gaps must not replace a complete one.
    """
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
        indexed += len(batch) - len(connector.index(batch, collection))
        transaction.savepoint(optimistic=True)
        release_memory()
    return indexed


def reindex_site(connector=None):
    """Send every catalogued object to a new collection, which then replaces the old one.

    Searches use the old collection until then, and keep it if anything fails.  Changes that
    others make in the meantime only reach the old one, ``synchronize`` finds them afterwards.

    :returns: a result dict for the views and services to render.
    """
    connector = connector or get_connector()
    collection = connector.create_collection()
    brains = all_brains()
    total = len(brains)
    indexed = index_documents(catalog_documents(brains), connector, collection)
    if total and not indexed:
        raise TypesenseError("Typesense accepted no document, the old collection stays in use.")
    connector.use_collection(collection)
    _forget_unsent()
    log.info(
        "Reindexed %d of %d catalogued objects into '%s'.",
        indexed,
        total,
        connector.collection_base_name,
    )
    return {
        "collection_name": connector.collection_base_name,
        "cleared": True,
        "catalog_count": total,
        "indexed": indexed,
    }


def rebuild(connector=None):
    """Reindex the site, and then repeat what others have changed during that time.

    Developers have to rebuild after they make a field private, so it is checked here.
    """
    check_private_fields()
    result = reindex_site(connector)
    transaction.commit()
    synchronize(connector)
    return result


def _forget_unsent():
    unsent = get_unsent(api.portal.get_tool("portal_catalog"))
    if unsent:
        unsent.clear()


def synchronize(connector=None):
    """Repair drift between the ZODB catalog and the Typesense collection.

    Indexes what Plone has and Typesense does not or only in an older version, and deletes
    documents for content Plone no longer knows about.  Cheaper than a full reindex, which
    is the point: this is the routine that can be run on a schedule.
    """
    connector = connector or get_connector()
    processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
    processQueue()
    processor.send_changes()
    catalog = api.portal.get_tool("portal_catalog")
    unsent = get_unsent(catalog)
    in_typesense = {document["id"]: document for document in _export(VERSION_FIELDS, connector)}
    in_catalog = dict(catalog_documents())
    missing = {uid: path for uid, path in in_catalog.items() if uid not in in_typesense}
    outdated = {
        uid: path
        for uid, path in in_catalog.items()
        if uid in in_typesense
        and (uid in unsent or not _is_current(catalog, path, in_typesense[uid]))
    }
    orphans = {
        uid: document.get("path")
        for uid, document in in_typesense.items()
        if uid not in in_catalog
    }
    with _latest_catalog() as latest:
        # What others have changed since this transaction began, Typesense has already.
        missing, outdated, orphans = (
            {uid: path for uid, path in documents.items() if _is_same(catalog, latest, path)}
            for documents in (missing, outdated, orphans)
        )
    indexed = index_documents({**missing, **outdated}.items(), connector)
    if orphans:
        log.info("Deleting %d orphan documents from Typesense.", len(orphans))
        connector.delete(sorted(orphans))
    _forget_unsent()
    results = {
        "catalog_count": len(in_catalog),
        "typesense_count": len(in_typesense),
        "missing": len(missing),
        "outdated": len(outdated),
        "orphans": len(orphans),
        "indexed": indexed,
        "deleted": len(orphans),
    }
    log.info("Synchronization complete: %r", results)
    return results


#: What ``_is_current`` compares.  Every edit, transition, move or new permission changes it.
VERSION_FIELDS = "id,path,modified,review_state,allowedRolesAndUsers"


def _is_current(catalog, path, document):
    """Return whether a document has the same state as the record in portal_catalog."""
    record = catalog._catalog.uids[path]
    metadata = catalog._catalog.getMetadataForRID(record)
    roles = catalog._catalog.getIndex("allowedRolesAndUsers").getEntryForObject(record)
    return (
        document.get("path") == path
        and document.get("modified") == epoch(metadata.get("modified"))
        and (document.get("review_state") or None) == (metadata.get("review_state") or None)
        # Only Typesense has the permissions if it replaces their index.
        and (roles is None or set(roles) == set(document.get("allowedRolesAndUsers") or ()))
    )


@contextmanager
def _latest_catalog():
    """Open portal_catalog as it is now, this transaction only sees an older state."""
    connection = api.portal.get()._p_jar.db().open(TransactionManager())
    try:
        path = api.portal.get_tool("portal_catalog").getPhysicalPath()
        yield connection.root()["Application"].unrestrictedTraverse(path, None)
    finally:
        connection.close()


def _is_same(catalog, latest, path):
    """Return whether nobody else has changed the record of this path."""
    if latest is None:
        return True
    ours, theirs = catalog._catalog, latest._catalog
    record = ours.uids.get(path)
    return record == theirs.uids.get(path) and (
        record is None or ours.data[record] == theirs.data[record]
    )
