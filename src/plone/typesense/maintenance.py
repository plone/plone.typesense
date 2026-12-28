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
from dataclasses import dataclass
from dataclasses import field
from itertools import islice
from plone import api
from plone.typesense import _
from plone.typesense import log
from plone.typesense.errors import LocalizedError
from plone.typesense.exposed_fields import check_private_fields
from plone.typesense.global_utilities.typesense import decode_export
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.indexes import epoch
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.interfaces import VERSION
from plone.typesense.queueprocessor import document_id
from plone.typesense.queueprocessor import get_not_viewable
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.queueprocessor import get_version
from plone.typesense.queueprocessor import IndexProcessor
from plone.typesense.queueprocessor import remember_unsent
from plone.typesense.queueprocessor import remember_viewable
from plone.typesense.read_permissions import get_private_fields
from plone.typesense.read_permissions import get_restricted_names
from plone.typesense.read_permissions import is_viewable
from plone.typesense.read_permissions import remember_removed_fields
from Products.CMFCore.indexing import processQueue
from transaction import TransactionManager
from ZODB.POSException import ConflictError
from zope.component import getUtility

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
    """Yield every record of portal_catalog, whoever may see it.

    It reads the records instead of searching, because a search can need Typesense.
    """
    catalog = api.portal.get_tool("portal_catalog")._catalog
    # The ids are small, while a list of the records would need more memory than a whole batch.
    yield from map(catalog.__getitem__, [*catalog.data.keys()])


def catalog_documents():
    """Yield the Typesense document id and the path of every catalogued object."""
    for brain in all_brains():
        path = brain.getPath()
        yield document_id(brain.portal_type, brain.UID or None, path), path


def typesense_uids(connector=None):
    """The document ids currently stored in the Typesense collection."""
    return {document["id"] for document in _export("id", connector)}


def _export(fields, connector=None):
    connector = connector or get_connector()
    documents = connector.get_client().collections[connector.collection_base_name].documents
    exported = documents.export({"include_fields": fields})
    return decode_export(exported)


def _release_regularly(items, *catalogs):
    """Yield the items, and keep the ZODB caches of the catalogs small in the meantime."""
    for number, item in enumerate(items, 1):
        yield item
        if number % 1000 == 0:
            for catalog in catalogs:
                catalog._p_jar.cacheGC()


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


class RejectedDocuments(LocalizedError, TypesenseError):
    """Typesense did not store all documents of a rebuild."""

    def __init__(self, count):
        message = _(
            "Typesense did not store ${count} documents, the old collection stays in use.",
            mapping={"count": count},
        )
        TypesenseError.__init__(self, message)
        self.messages = (message,)


@dataclass
class IndexedDocuments:
    """What has become of documents, those without success are given as their ids and paths."""

    count: int = 0
    #: Content whose values could not be read, nothing was sent.
    unreadable: dict = field(default_factory=dict)
    #: Documents that Typesense did not store.
    rejected: dict = field(default_factory=dict)
    #: Items that some users find without the right to view them, see ``is_viewable``.
    not_viewable: set = field(default_factory=set)


def index_documents(documents, connector=None, collection=None):
    """Index pairs of a document id and a path in batches, return ``IndexedDocuments``.

    If Typesense does not take a batch at all, the error goes to the caller.
    """
    connector = connector or get_connector()
    processor = IndexProcessor()
    portal = api.portal.get()
    documents = iter(documents)
    result = IndexedDocuments()
    while pairs := list(islice(documents, get_index_batch_size())):
        batch = []
        restricted = get_restricted_names()
        for uid, path in pairs:
            data = None
            try:
                obj = portal.unrestrictedTraverse(path, None)
                obj = processor.get_object(uid) if obj is None else obj
                if obj is not None:
                    viewable = is_viewable(obj)
                    data = processor.get_data(
                        uid, obj=obj, viewable=viewable, restricted=restricted
                    )
                    if data and not viewable:
                        result.not_viewable.add(uid)
            except Exception:  # NOQA W0703 - one bad object must not abandon the rest
                log.exception("Could not read the values of %s.", path)
            if data:
                batch.append({**data, "id": uid})
            else:
                result.unreadable[uid] = path
        rejected = {*connector.index(batch, collection)}
        result.rejected |= {uid: path for uid, path in pairs if uid in rejected}
        result.count += len(batch) - len(rejected)
        transaction.savepoint(optimistic=True)
        release_memory()
    return result


def reindex_site(connector=None, before=None):
    """Send every catalogued object to a new collection, which then replaces the old one.

    Searches use the old collection until then, and keep it if anything fails.  Content that
    cannot be read is left out, and also what others change in the meantime, because that only
    reaches the old collection.  Searches hide both until ``synchronize`` or a later change.

    ``before`` is portal_catalog before this transaction has rebuilt it.

    :returns: a result dict for the views and services to render.
    :raises ExposedPrivateFields: if portal_catalog has a private field.
    """
    check_private_fields()
    connector = connector or get_connector()
    catalog = api.portal.get_tool("portal_catalog")
    before = catalog if before is None else before
    collection = connector.create_collection()
    documents = index_documents(catalog_documents(), connector, collection)
    total = documents.count + len(documents.unreadable) + len(documents.rejected)
    if documents.rejected or (total and not documents.count):
        raise RejectedDocuments(len(documents.rejected) or total)
    changed = _changed_by_others(before, catalog_documents())
    connector.delete(changed, collection)
    connector.use_collection(collection)
    # Others could change the old collection until now.
    late = {
        uid: path
        for uid, path in _changed_by_others(before, catalog_documents()).items()
        if uid not in changed
    }
    failed = {**documents.unreadable, **changed, **late}
    known = [*get_unsent(catalog), *get_not_viewable(catalog)]
    _settle(catalog, known, failed, documents.not_viewable)
    remember_removed_fields(catalog, get_private_fields())
    connector.delete(late)
    log.info(
        "Reindexed %d of %d catalogued objects into '%s'.",
        documents.count,
        total,
        connector.collection_base_name,
    )
    return {
        "collection_name": connector.collection_base_name,
        "cleared": True,
        "catalog_count": total,
        "indexed": documents.count,
        "failed": len(failed),
    }


def rebuild(connector=None):
    """Reindex the site, and then repeat what others have changed during that time."""
    # Nothing is saved if the site has to be corrected first.
    check_private_fields()
    # This keeps changed settings, and the values are as recent as possible.
    transaction.commit()
    result = reindex_site(connector)
    removed_fields = get_private_fields()
    try:
        transaction.commit()
    except ConflictError:
        log.info("Others have changed portal_catalog, the synchronization compares it again.")
        transaction.abort()
        remember_removed_fields(api.portal.get_tool("portal_catalog"), removed_fields)
    return {**result, "failed": synchronize(connector)["failed"]}


def _settle(catalog, documents, failed, not_viewable):
    """Let searches find these documents again, except for the failed ones.

    ``documents`` and ``not_viewable`` are ids, ``failed`` also has the paths.
    """
    for uid in {*documents, *not_viewable} - failed.keys():
        remember_viewable(catalog, uid, uid not in not_viewable)
    if failed:
        paths = sorted(filter(None, failed.values()))
        log.warning("Searches hide these items until they are sent again: %s", ", ".join(paths))
    remember_unsent(catalog, {uid: {path} for uid, path in failed.items()})
    unsent = get_unsent(catalog)
    for uid in documents:
        if uid in unsent and uid not in failed:
            del unsent[uid]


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
    exported = _export(VERSION_FIELDS, connector)
    in_catalog = dict(_release_regularly(catalog_documents(), catalog))
    in_typesense, outdated, orphans = set(), {}, {}
    for document in _release_regularly(exported, catalog):
        uid = document["id"]
        in_typesense.add(uid)
        path = in_catalog.get(uid)
        if path is None:
            orphans[uid] = document.get("path")
        elif uid in unsent or not _is_current(catalog, uid, path, document):
            outdated[uid] = path
    missing = {uid: path for uid, path in in_catalog.items() if uid not in in_typesense}
    removed = [uid for uid in unsent if uid not in in_catalog and uid not in in_typesense]
    # What others have changed since this transaction began, Typesense has already.
    drift = {**missing, **outdated, **orphans}
    skipped = _changed_by_others(catalog, drift.items())
    missing, outdated, orphans = (
        {uid: path for uid, path in documents.items() if uid not in skipped}
        for documents in (missing, outdated, orphans)
    )
    repaired = IndexedDocuments()
    try:
        repaired = index_documents({**missing, **outdated}.items(), connector)
        if orphans:
            log.info("Deleting %d orphan documents from Typesense.", len(orphans))
            connector.delete(sorted(orphans))
    finally:
        # Their new documents may have been replaced by the older ones of this transaction.
        replaced = _changed_by_others(catalog, {**missing, **outdated, **orphans}.items())
        remember_unsent(catalog, {uid: {path} for uid, path in replaced.items()})
    connector.delete(replaced)
    failed = {**repaired.unreadable, **repaired.rejected, **replaced}
    _settle(catalog, [*missing, *outdated, *orphans, *removed], failed, repaired.not_viewable)
    results = {
        "catalog_count": len(in_catalog),
        "typesense_count": len(in_typesense),
        "missing": len(missing),
        "outdated": len(outdated),
        "orphans": len(orphans),
        "indexed": repaired.count,
        "deleted": len(orphans),
        "failed": len(failed),
    }
    log.info("Synchronization complete: %r", results)
    return results


#: These dates decide who finds an item, but changing them does not have to modify it.
DATE_FIELDS = ("modified", "effective", "expires")

#: What ``_is_current`` compares.  Every edit, transition, move or new permission changes it.
VERSION_FIELDS = ",".join(
    ("id", "path", "review_state", "allowedRolesAndUsers", VERSION, *DATE_FIELDS)
)


def _is_current(catalog, uid, path, document):
    """Return whether a document has the same state as the record in portal_catalog."""
    record = catalog._catalog.uids[path]
    metadata = catalog._catalog.getMetadataForRID(record)
    roles = catalog._catalog.getIndex("allowedRolesAndUsers").getEntryForObject(record)
    viewable = uid not in get_not_viewable(catalog)
    return (
        document.get("path") == path
        and document.get(VERSION) == get_version(catalog, path, viewable)
        and all(
            document.get(name) == epoch(metadata.get(name))
            for name in DATE_FIELDS
            if name in metadata and name in catalog.indexes()
        )
        and (document.get("review_state") or None) == (metadata.get("review_state") or None)
        # Only Typesense has the permissions if it replaces their index.
        and (roles is None or set(roles) == set(document.get("allowedRolesAndUsers") or ()))
    )


@contextmanager
def latest_catalog():
    """Open portal_catalog as it is now, this transaction only sees an older state."""
    connection = api.portal.get()._p_jar.db().open(TransactionManager())
    try:
        path = api.portal.get_tool("portal_catalog").getPhysicalPath()
        yield connection.root()["Application"].unrestrictedTraverse(path, None)
    finally:
        connection.close()


def _changed_by_others(before, documents):
    """Return those of the documents that other transactions have changed in portal_catalog."""
    processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
    own = processor.get_changed_ids()
    with latest_catalog() as latest:
        if latest is None:
            return {}
        return {
            uid: path
            for uid, path in _release_regularly(documents, before, latest)
            if uid not in own and _get_state(before, uid, path) != _get_state(latest, uid, path)
        }


def _get_state(catalog, uid, path):
    """Return what portal_catalog knows about an item, or None if it has no record of it."""
    is_open = uid not in get_not_viewable(catalog)
    catalog = catalog._catalog
    record = catalog.uids.get(path)
    if record is None:
        return None
    # New permissions of a folder do not change the metadata of its content.
    indexes = map(catalog.getIndex, ("allowedRolesAndUsers", "effectiveRange"))
    entries = [index.getEntryForObject(record) for index in indexes]
    return catalog.data.get(record), is_open, *entries
