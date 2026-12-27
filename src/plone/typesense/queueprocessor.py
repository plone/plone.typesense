import threading

import httpx
import transaction
from typesense import exceptions as typesense_exceptions

from plone.app.uuid.utils import uuidToObject
from plone.indexer.interfaces import IIndexableObject
from plone.uuid.interfaces import IUUID
from zope.component import getUtility, queryMultiAdapter
from zope.interface import implementer

from plone import api
from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.indexes import get_index
from plone.typesense.interfaces import (
    IndexingActions,
    ITypesenseSearchIndexQueueProcessor,
)
from plone.typesense.blob_extraction import get_searchable_blob_text


#: Interfaces Plone generates per site for every Dexterity type. Their names
#: contain a random component, so nothing can usefully query them, and they are
#: pure weight in every document.
GENERATED_SCHEMA_PREFIX = "plone.dexterity.schema.generated."

#: The Plone site root has a UID like anything else, but it is indexed under
#: this id instead. Anything comparing Plone's ids with Typesense's has to use
#: the same convention or the site root looks permanently out of sync.
PORTAL_DOCUMENT_ID = "/"

#: Errors raised when the Typesense backend is unreachable or rejects a
#: request. These must never break the surrounding Plone transaction: the
#: content has already been written to the ZODB, only the search index is
#: (temporarily) out of sync, and it can be reconciled with a reindex.
INDEXING_BACKEND_ERRORS = (
    typesense_exceptions.TypesenseClientError,
    httpx.HTTPError,
    OSError,
)


def document_id(portal_type, uid, path):
    """Return the id of the Typesense document: comments have no UID, only a path."""
    return PORTAL_DOCUMENT_ID if portal_type == "Plone Site" else uid or path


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
    _actions: IndexingActions = None
    rebuild: bool = False

    @property
    def ts_connector(self):
        """Return Typesense connector tool."""
        if not self._ts_connector:
            self._ts_connector = getUtility(ITypesenseConnector)
        return self._ts_connector

    @property
    def active(self):
        """ Typesense active?"""
        return self.ts_connector.enabled

    @property
    def ts_client(self):
        return self.ts_connector.get_client()

    def ts_index(self, objects):
        """index objects in Typesense"""
        log.debug("ts_index: %r", objects)
        self.ts_connector.index(objects)

    def ts_update(self, objects, paths):
        """Update documents, and index those completely that Typesense does not have."""
        log.debug("ts_update: %r", objects)
        missing = self.ts_connector.update(objects)
        if missing:
            objects = {
                uid: api.portal.get().unrestrictedTraverse(paths[uid], None) for uid in missing
            }
            self.ts_index([
                {**self.get_data(uid, obj=obj), "id": uid}
                for uid, obj in objects.items()
                if obj is not None
            ])

    def ts_delete(self, uuids):
        """delete documents from Typesense"""
        log.debug("ts_delete: %r", uuids)
        self.ts_connector.delete(uuids)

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
        wrapped_object = self.wrap_object(obj)
        catalog = self.catalog
        data = {}
        for name in catalog.indexes():
            if attributes and name not in attributes:
                continue
            index = get_index(catalog, name)
            if index is None:
                continue
            if attributes:
                # Typesense keeps the old value of a field that is missing in an update.
                data |= dict.fromkeys(field["name"] for field in index.get_schema())
            try:
                fields = index.get_fields(wrapped_object)
            except Exception:  # NOQA W0703 - one broken indexer must not hide the content
                log.exception("Could not index %s of %s.", name, obj.absolute_url_path())
                continue
            if name == "object_provides" and name in fields:
                fields[name] = _trim_object_provides(fields[name])
            data |= fields
        if not attributes or "SearchableText" in attributes:
            self._enrich_with_blob_text(obj, data)
        if not attributes:
            data = {name: value for name, value in data.items() if value is not None}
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
        existing = index_data.get("SearchableText") or ""
        if text in existing:
            return
        index_data["SearchableText"] = f"{existing} {text}".strip()

    def _clean_up(self):
        self._actions = None

    @property
    def actions(self) -> IndexingActions:
        if not self._actions:
            self._actions = IndexingActions(
                index={},
                reindex={},
                unindex={},
                uuid_path={},
                all_paths={},
            )
        return self._actions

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

    @property
    def rebuild(self):
        if not self.active:
            return
        return False
        # return IReindexActive.providedBy(getRequest())

    def _uuid_path(self, obj):
        path = "/".join(obj.getPhysicalPath())
        uuid = document_id(obj.portal_type, IUUID(obj, None), path)
        return uuid, path

    def index(self, obj, attributes=None):
        """queue an index operation for the given object and attributes"""
        if not self.active:
            return
        actions = self.actions
        uuid, path = self._uuid_path(obj)
        actions.remember_path(uuid, path)
        if self.rebuild:
            # During rebuild we index everything
            attributes = self.all_attributes
            is_reindex = False
        else:
            attributes = set(attributes) if attributes else set()
            is_reindex = bool(attributes) and not attributes >= self.all_attributes
        attributes = attributes if is_reindex else None
        data = self.get_data(uuid, attributes, obj)
        # Something queued for removal and then indexed again is staying.
        actions.unindex.pop(uuid, None)
        if is_reindex and uuid in actions.index:
            # Reindexing something that was not processed yet
            actions.index[uuid].update(data)
            return
        if is_reindex:
            # Partial reindexes accumulate: a single workflow transition
            # queues one per index (review_state, allowedRolesAndUsers, ...)
            # and each carries only its own value, so replacing here would
            # drop every attribute but the last.
            actions.reindex.setdefault(uuid, {}).update(data)
            return
        # A full index supersedes any pending partial reindex.
        actions.reindex.pop(uuid, None)
        actions.index[uuid] = data

    def reindex(self, obj, attributes=None, update_metadata=False):
        """queue a reindex operation for the given object and attributes"""
        if not self.active:
            return
        log.debug("reindex: %s: %r", obj.id, attributes)
        self.index(obj, attributes)

    def unindex(self, obj):
        """queue an unindex operation for the given object"""
        if not self.active:
            return
        actions = self.actions
        uuid, path = self._uuid_path(obj)
        actions.remember_path(uuid, path)
        # Anything queued for (re)indexing is moot once the object is gone.
        actions.index.pop(uuid, None)
        actions.reindex.pop(uuid, None)
        actions.unindex[uuid] = path
        log.debug("unindex: %s (%s)", uuid, path)

    def begin(self):
        """called before processing of the queue is started"""
        log.debug("begin()")

    def commit(self, wait=None):
        """called after processing of the queue has ended"""
        log.debug("commit()")
        self.commit_ts()

    def commit_ts(self, wait=None):
        """Send the collected changes, a failure must not keep the content from being saved."""
        actions, self._actions = self._actions, None
        if not actions or not self.active:
            return
        data = {}
        for action, uuid, payload in actions.all():
            data.setdefault(action, []).append(
                uuid if action == "delete" else {**payload, "id": uuid}
            )
        log.debug("commit_ts actions: %r", sorted(data))
        try:
            if "index" in data:
                self.ts_index(data["index"])
            if "update" in data:
                self.ts_update(data["update"], actions.uuid_path)
            if "delete" in data:
                self.ts_delete(data["delete"])
        except INDEXING_BACKEND_ERRORS as exc:
            log.error(
                "Typesense indexing failed; the content was saved but is not up to date in the "
                "search index, rebuild the collection. Reason: %r",
                exc,
            )

    def send_before_search(self):
        """Send the changes of a transaction that may still be aborted.

        ZCatalog finds content in the transaction that creates it.  Typesense knows no
        transactions, so its documents have to be put back after an abort.
        """
        if not self._actions:
            return
        current = transaction.get()
        try:
            sent = current.data(self)
        except KeyError:
            sent = {}
            current.set_data(self, sent)
            current.addAfterAbortHook(self._put_back, (sent,))
        for uuid, paths in self._actions.all_paths.items():
            sent.setdefault(uuid, set()).update(paths)
        self.commit_ts()

    def _put_back(self, sent):
        try:
            objects = {uuid: self._find_object(uuid, paths) for uuid, paths in sent.items()}
            self.ts_index([
                {**self.get_data(uuid, obj=obj), "id": uuid}
                for uuid, obj in objects.items()
                if obj is not None
            ])
            self.ts_delete([uuid for uuid, obj in objects.items() if obj is None])
        except Exception:  # NOQA W0703 - the transaction is over, nobody handles this
            log.exception("Typesense keeps documents of an aborted transaction: %r", sorted(sent))

    def _find_object(self, uuid, paths):
        """Return the object with this document id at one of the paths it had."""
        for path in paths:
            obj = api.portal.get().unrestrictedTraverse(path, None)
            if obj is not None and self._uuid_path(obj) == (uuid, path):
                return obj
        return None

    def abort(self):
        """called if processing of the queue needs to be aborted"""
        log.debug("abort()")
        self._clean_up()

