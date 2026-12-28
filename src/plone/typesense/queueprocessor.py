"""Collect what changes in portal_catalog and send it to Typesense."""

from Acquisition import aq_base
from BTrees.OOBTree import OOBTree
from contextlib import contextmanager
from DateTime import DateTime
from plone import api
from plone.app.uuid.utils import uuidToObject
from plone.indexer.interfaces import IIndexableObject
from plone.typesense import log
from plone.typesense.blob_extraction import get_searchable_blob_text
from plone.typesense.global_utilities.typesense import BACKEND_ERRORS
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.indexer_code import find_indexer
from plone.typesense.indexer_code import get_allowed_fields
from plone.typesense.indexer_code import get_source_names
from plone.typesense.indexes import get_index
from plone.typesense.interfaces import IndexingActions
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.interfaces import VERSION
from plone.typesense.read_permissions import get_restricted_fields
from plone.typesense.read_permissions import get_restricted_names
from plone.typesense.read_permissions import PRIVATE_FIELDS
from plone.typesense.read_permissions import without_restricted_fields
from plone.typesense.text import separate_words
from plone.typesense.text import split_long_text
from plone.typesense.transactions import TransactionChanges
from plone.uuid.interfaces import IUUID
from Products.CMFCore.indexing import processQueue
from random import sample
from weakref import WeakSet
from ZODB.POSException import ConflictError
from zope.component import getUtility
from zope.component import queryMultiAdapter
from zope.interface import implementer

import threading
import transaction


#: Interfaces Plone generates per site for every Dexterity type. Their names
#: contain a random component, so nothing can usefully query them, and they are
#: pure weight in every document.
GENERATED_SCHEMA_PREFIX = "plone.dexterity.schema.generated."

#: The Plone site root has a UID like anything else, but it is indexed under
#: this id instead. Anything comparing Plone's ids with Typesense's has to use
#: the same convention or the site root looks permanently out of sync.
PORTAL_DOCUMENT_ID = "/"

#: portal_catalog keeps the ids and paths of documents here that Typesense may have wrong.
UNSENT = "_typesense_unsent"

#: How many of them one change sends along, so that saving stays fast.
MAX_REPEATED = 50

#: More changes than that are sent before the commit, because they take a lot of memory.
MAX_QUEUED = 500


def document_id(portal_type, uid, path):
    """Return the id of the Typesense document: comments have no UID, only a path."""
    return PORTAL_DOCUMENT_ID if portal_type == "Plone Site" else uid or path


def get_version(catalog, path):
    """Return when the content of a record was modified, in microseconds.

    The dates of the other fields are full minutes, which hides a second edit in one minute.
    """
    record = catalog._catalog.uids.get(path)
    if record is None:
        return None
    modified = catalog._catalog.getMetadataForRID(record).get("modified")
    return modified.micros() if isinstance(modified, DateTime) else None


def get_unsent(catalog):
    """Return the possible paths of the documents that Typesense may have wrong, by their ids."""
    return getattr(aq_base(catalog), UNSENT, None) or {}


def remember_unsent(catalog, documents):
    """Hide documents until Typesense has them right, given as their ids and possible paths."""
    if not documents:
        return
    unsent = getattr(aq_base(catalog), UNSENT, None)
    if unsent is None:
        unsent = OOBTree()
        setattr(catalog, UNSENT, unsent)
    for uuid, paths in documents.items():
        known = {*unsent.get(uuid, ())}
        # Writing the same value again would only cause conflicts with other transactions.
        if not known.issuperset(paths):
            unsent[uuid] = tuple(known.union(paths))


def _get_allowed_fields(obj, catalog, index):
    """Return the private fields that the indexers of an index may read."""
    indexers = [find_indexer(obj, catalog, name) for name in get_source_names(index.index)]
    return frozenset().union(*map(get_allowed_fields, indexers))


def _trim_object_provides(values):
    """Drop the per-site generated schema interfaces from object_provides.

    Everything else is kept: object_provides is a real query index, and
    dropping a name silently breaks any search using it.
    """
    return [v for v in values if not str(v).startswith(GENERATED_SCHEMA_PREFIX)]


@implementer(ITypesenseSearchIndexQueueProcessor)
class IndexProcessor(threading.local):
    """Sends the changes of a transaction to Typesense.

    All threads share the registered utility, but each has its own transaction.
    """

    _ts_connector = None
    _paused = False

    def __init__(self):
        #: Search results that have not loaded all of their pages yet.
        self.open_results = WeakSet()

    @property
    def ts_connector(self):
        """Return Typesense connector tool."""
        if not self._ts_connector:
            self._ts_connector = getUtility(ITypesenseConnector)
        return self._ts_connector

    @property
    def active(self):
        """Whether changes have to be sent to Typesense."""
        return not self._paused and self.ts_connector.enabled

    @contextmanager
    def paused(self):
        """Ignore changes of portal_catalog that do not come from changes of the content."""
        before, self._paused = self._paused, True
        try:
            yield
        finally:
            self._paused = before

    @property
    def catalog(self):
        """Return the portal catalog."""
        return api.portal.get_tool("portal_catalog")

    @property
    def all_attributes(self):
        return set(self.catalog.indexes())

    def get_data(self, uuid, attributes=None, obj=None):
        """Return the document fields for ``attributes``, or for all indexes."""
        if obj is None:
            obj = self._get_object(uuid)
        if obj is None:
            log.warning("Could not find an object for %s.", uuid)
            return {}
        private = sorted({name for _schema, name, _permission in get_restricted_fields(obj)})
        original = obj
        obj, has_public_text = without_restricted_fields(original)
        wrapped_object = self.wrap_object(obj)
        catalog = self.catalog
        restricted = get_restricted_names()
        data = {}
        for name in catalog.indexes():
            if name in restricted or (attributes and name not in attributes):
                continue
            index = get_index(catalog, name)
            if index is None:
                continue
            if attributes:
                # Typesense keeps the old value of a field that is missing in an update.
                data |= dict.fromkeys(field["name"] for field in index.get_schema())
            if not (has_public_text or index.filter_query):
                continue
            source = wrapped_object
            allowed = _get_allowed_fields(original, catalog, index) if private else ()
            if allowed:
                source = self.wrap_object(without_restricted_fields(original, allowed)[0])
            try:
                fields = index.get_fields(source)
            except Exception:  # NOQA W0703 - one broken indexer must not hide the content
                log.exception("Could not index %s of %s.", name, obj.absolute_url_path())
                continue
            if name == "object_provides" and name in fields:
                fields[name] = _trim_object_provides(fields[name])
            data |= fields
        if has_public_text and (not attributes or "SearchableText" in attributes):
            self._enrich_with_blob_text(obj, data)
        if data:
            data[VERSION] = get_version(catalog, "/".join(original.getPhysicalPath()))
        if not attributes:
            data = {name: value for name, value in data.items() if value is not None}
            if private:
                data[PRIVATE_FIELDS] = private
        return data

    @staticmethod
    def _get_object(uuid):
        if uuid == PORTAL_DOCUMENT_ID:
            return api.portal.get()
        if uuid.startswith("/"):
            return api.portal.get().unrestrictedTraverse(uuid, None)
        return uuidToObject(uuid, unrestricted=True)

    def _enrich_with_blob_text(self, obj, index_data):
        """Add text from files Plone's own indexer could not read.

        ``plone.app.contenttypes.indexers.SearchableText_file`` already runs
        blob content through ``portal_transforms``.  Where no transform path
        exists — a PDF without ``pdftotext``, a .docx without an office
        converter — the file's text is in ``SearchableText`` nowhere, and this
        fills the gap.  It never raises: a file we cannot read must not stop
        the rest of the document being indexed.
        """
        try:
            text = get_searchable_blob_text(obj)
        except Exception:  # NOQA W0703
            log.warning(
                "Could not extract blob text for %s",
                getattr(obj, "id", obj),
                exc_info=True,
            )
            return
        if not text:
            return
        existing = index_data.get("SearchableText") or []
        if any(text in part for part in existing):
            return
        index_data["SearchableText"] = [*existing, *split_long_text(separate_words(text))]

    def wrap_object(self, obj):
        wrapped_object = None
        if not IIndexableObject.providedBy(obj):
            # This is the CMF 2.2 compatible approach, which should be used
            # going forward
            wrapper = queryMultiAdapter((obj, self.catalog), IIndexableObject)
            wrapped_object = wrapper if wrapper is not None else obj
        else:
            wrapped_object = obj
        return wrapped_object

    def _uuid_path(self, obj):
        path = "/".join(obj.getPhysicalPath())
        uuid = document_id(getattr(obj, "portal_type", None), IUUID(obj, None), path)
        return uuid, path

    # -- collect the changes of a transaction

    def get_changes(self):
        """Return the changes of the current transaction, or None if there are none."""
        try:
            return transaction.get().data(self)
        except KeyError:
            return None

    def get_changed_ids(self):
        """Return the ids of all documents that the current transaction has changed."""
        changes = self.get_changes()
        return {*changes.sent, *changes.actions.all_paths} if changes else set()

    @property
    def actions(self):
        """The changes to send before the next search or the commit."""
        changes = self.get_changes()
        if changes is None:
            changes = TransactionChanges()
            current = transaction.get()
            current.set_data(self, changes)
            current.addAfterAbortHook(self._put_back, (changes,))
        changes.register(self._before_commit)
        return changes.actions

    def index(self, obj, attributes=None):
        """Queue the values of the given indexes, or a complete document without them."""
        if not self.active:
            return
        uuid, path = self._uuid_path(obj)
        attributes = set(attributes or ())
        is_update = bool(attributes) and not attributes >= self.all_attributes
        try:
            data = self.get_data(uuid, attributes if is_update else None, obj)
        except ConflictError:
            raise
        except Exception:  # NOQA W0703 - the content has to be saved anyway
            log.exception("Could not read the values of %s, nobody finds it for now.", path)
            self._hide(uuid, path)
            return
        if is_update and not data:
            return
        actions = self.actions
        actions.remember_path(uuid, path)
        # Something queued for removal and then indexed again is staying.
        actions.unindex.pop(uuid, None)
        if is_update and uuid not in actions.index:
            # One workflow transition updates several indexes one after the other.
            actions.reindex[uuid] = {**actions.reindex.get(uuid, {}), **data}
        else:
            actions.reindex.pop(uuid, None)
            actions.index[uuid] = {**actions.index[uuid], **data} if is_update else data
        if len(actions) >= MAX_QUEUED:
            self.send_changes()

    def _hide(self, uuid, path):
        """Drop what is queued for a document, it is older than the content."""
        actions = self.actions
        actions.remember_path(uuid, path)
        for queued in (actions.index, actions.reindex, actions.unindex):
            queued.pop(uuid, None)
        remember_unsent(self.catalog, {uuid: actions.all_paths[uuid]})

    def unindex(self, uuid, path):
        """Queue the removal of a document."""
        if not self.active:
            return
        actions = self.actions
        actions.remember_path(uuid, path)
        actions.index.pop(uuid, None)
        actions.reindex.pop(uuid, None)
        actions.unindex[uuid] = path

    # -- send them

    def _before_commit(self):
        self.get_changes().hooked = False
        # Items can still be waiting in the queue of portal_catalog.
        processQueue()
        self.send_changes()

    def send_changes(self):
        """Send everything that has changed in this transaction so far.

        A failure of Typesense must not keep the content from being saved.  portal_catalog
        remembers the documents then until Typesense has confirmed a complete one or its removal.
        Searches hide them, and they are sent with one of the next changes.
        """
        changes = self.get_changes()
        if changes is None or not (changes.actions or changes.outdated) or not self.active:
            return
        with self.paused():
            try:
                for result in list(self.open_results):
                    result.load_all_pages()
            except BACKEND_ERRORS:
                log.exception("Could not load all results before the content changes.")
        self.open_results.clear()
        actions, repeated = changes.take()
        unsent = get_unsent(self.catalog)
        # The fields of an update are not enough if Typesense lacks an earlier change.
        waiting = {uuid for uuid in actions.reindex if uuid in unsent}
        # A random choice, so that documents that always fail do not block the others.
        waiting.update(sample(list(unsent), min(len(unsent), MAX_REPEATED)))
        for uuid in waiting:
            repeated[uuid] = {*repeated.get(uuid, ()), *unsent[uuid]}
        try:
            failed = self._read_again(repeated, actions)
            failed |= self._send(actions)
        except BACKEND_ERRORS:
            log.exception("Typesense did not get the changes, they are sent later.")
            failed = set(actions.all_paths)
        except Exception:
            # A search can handle this error, but the commit must not miss the changes.
            changes.roll_back(actions)
            raise
        remember_unsent(self.catalog, {uuid: actions.all_paths[uuid] for uuid in failed})
        for uuid in (actions.index.keys() | actions.unindex.keys()) - failed:
            if uuid in unsent:
                del unsent[uuid]

    def _read_again(self, documents, actions):
        """Queue documents that Typesense may have wrong, given as their ids and paths.

        Returns the ids of those that cannot be read.
        """
        unreadable = set()
        for uuid, paths in documents.items():
            if uuid in actions.index or uuid in actions.unindex:
                continue
            actions.reindex.pop(uuid, None)
            obj, path = self._find_object(uuid, {*paths, *actions.all_paths.get(uuid, ())})
            actions.remember_path(uuid, path)
            if obj is None:
                actions.unindex[uuid] = path
                continue
            try:
                actions.index[uuid] = self.get_data(uuid, obj=obj)
            except ConflictError:
                raise
            except Exception:  # NOQA W0703 - it must not keep other content from being saved
                log.exception("Could not read the values of %s.", path)
                unreadable.add(uuid)
        return unreadable

    def _send(self, actions):
        """Send the changes and return the ids of the documents that Typesense did not store."""
        connector = self.ts_connector
        updates = [{**data, "id": uuid} for uuid, data in actions.reindex.items()]
        with connector.request():
            incomplete = {uuid: actions.all_paths[uuid] for uuid in connector.update(updates)}
            failed = self._read_again(incomplete, actions)
            documents = [{**data, "id": uuid} for uuid, data in actions.index.items()]
            failed.update(connector.index(documents))
            connector.delete(actions.unindex)
        return failed

    def _find_object(self, uuid, paths):
        """Return the object with this document id and its path, it can have moved."""
        for path in paths:
            obj = api.portal.get().unrestrictedTraverse(path, None)
            if obj is not None and self._uuid_path(obj) == (uuid, path):
                return obj, path
        return None, next(iter(paths))

    def _put_back(self, changes):
        """Undo what Typesense has learned about an aborted transaction."""
        if not changes.sent:
            return
        message = "Typesense keeps documents of an aborted transaction, run @@typesense-sync: %r"
        try:
            # Another transaction can have changed the same content in the meantime.
            connection = api.portal.get()._p_jar
            if connection is not None:
                connection.newTransaction(None)
            actions = IndexingActions()
            failed = self._read_again(changes.sent, actions)
            failed |= self._send(actions)
        except Exception:  # NOQA W0703 - the transaction is over, nobody handles this
            log.exception(message, sorted(changes.sent))
        else:
            if failed:
                log.error(message, sorted(failed))
