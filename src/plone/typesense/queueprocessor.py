import httpx
from typesense import exceptions as typesense_exceptions

from plone.app.uuid.utils import uuidToObject
from plone.indexer.interfaces import IIndexableObject, IIndexer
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
from plone.typesense.utils import get_ts_only_indexes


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


def document_id(portal_type, uid):
    """The Typesense document id for a catalogued object."""
    return PORTAL_DOCUMENT_ID if portal_type == "Plone Site" else uid


def _trim_object_provides(values):
    """Drop the per-site generated schema interfaces from object_provides.

    Everything else is kept: object_provides is a real query index, and
    dropping a name silently breaks any search using it.
    """
    return [v for v in values if not str(v).startswith(GENERATED_SCHEMA_PREFIX)]


@implementer(ITypesenseSearchIndexQueueProcessor)
class IndexProcessor:
    """ """

    _ts_connector = None
    _ts_client = None
    _all_attributes = None
    _ts_attributes = None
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
        """return Typesense client"""
        if not self._ts_client:
            self._ts_client = self.ts_connector.get_client()
        return self._ts_client

    def ts_index(self, objects):
        """index objects in Typesense"""
        log.debug("ts_index: %r", objects)
        self.ts_connector.index(objects)

    def ts_update(self, objects):
        """update indexed objects in Typesense"""
        log.debug("ts_update: %r", objects)
        self.ts_connector.update(objects)

    def ts_delete(self, uuids):
        """delete documents from Typesense"""
        log.debug("ts_delete: %r", uuids)
        self.ts_connector.delete(uuids)

    @property
    def catalog(self):
        """Return the portal catalog."""
        return api.portal.get_tool("portal_catalog")

    @property
    def ts_attributes(self):
        """Return all attributes defined in portal catalog."""
        if not self._ts_attributes:
            self._ts_attributes = get_ts_only_indexes()
        return self._ts_attributes

    @property
    def all_attributes(self):
        """Return all attributes defined in portal catalog."""
        if not self._all_attributes:
            catalog = self.catalog
            ts_indexes = self.ts_attributes
            catalog_indexes = set(catalog.indexes())
            self._all_attributes = ts_indexes.union(catalog_indexes)
        return self._all_attributes

    def get_data(self, uuid, attributes=None):
        method = self.get_data_for_ts
        # if use_redis():
        #     method = self.get_data_for_redis
        return method(uuid, attributes=attributes)

    def get_data_for_ts(self, uuid, attributes=None):
        """Data to be sent to Typesense."""
        index_data = {}
        obj = api.portal.get() if uuid == "/" else uuidToObject(uuid, unrestricted=True)
        if not obj:
            log.warning(f"could not find obj for: {uuid}")
            return index_data
        wrapped_object = self.wrap_object(obj)
        attributes = attributes if attributes else self.all_attributes
        catalog = self.catalog
        for index_name in attributes:
            value = None
            index = get_index(catalog, index_name)
            if index is not None:
                try:
                    # value = get_index_value(wrapped_object, index)
                    value = index.get_value(wrapped_object)
                except Exception as exc:  # NOQA W0703
                    path = "/".join(obj.getPhysicalPath())
                    log.error(f"Error indexing value: {path}: {index_name}\n{exc}")
                    value = None
                if value == "None":
                    value = None
                # sometimes review state is an empty list, let's fix that
                if index_name == "review_state" and isinstance(value, list):
                    value = "".join(value)
                if index_name == "total_comments" and isinstance(value, list):
                    value = len(value) and value[0] or 0
                if index_name == "object_provides" and isinstance(value, (list, tuple)):
                    value = _trim_object_provides(value)
            elif index_name in self.ts_attributes:
                indexer = queryMultiAdapter(
                    (wrapped_object, catalog), IIndexer, name=index_name
                )
                if indexer:
                    value = indexer()
                else:
                    attr = getattr(obj, index_name, None)
                    value = attr() if callable(attr) else value
            # Use str, if bytes value
            value = (
                value.decode("utf-8", "ignore") if isinstance(value, bytes) else value
            )
            if value is None:
                # Leave the field out rather than sending "": Typesense types
                # its fields, and an empty string in an int32 field is a 400
                # for the whole document. A missing optional field is simply
                # absent, which is what "no value" means.
                continue
            if isinstance(value, dict):
                # Some indexes contribute several flat fields (a path plus its
                # ancestors and depth, a date range's two ends). They are
                # merged in flat rather than nested, because the collection
                # does not enable nested fields.
                index_data.update(value)
            else:
                index_data[index_name] = value

        # additional_providers = [
        #     adapter for adapter in getAdapters((obj,), IAdditionalIndexDataProvider)
        # ]
        # if additional_providers:
        #     for _, adapter in additional_providers:
        #         index_data.update(adapter(catalog, index_data))
        self._enrich_with_blob_text(obj, index_data)
        log.debug("index_data for %s: %r", uuid, index_data)
        return index_data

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
        self._ts_attributes = None
        self._all_attributes = None
        self._actions = None

    @property
    def actions(self) -> IndexingActions:
        if not self._actions:
            self._actions = IndexingActions(
                index={},
                reindex={},
                unindex={},
                uuid_path={},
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
        uuid = document_id(obj.portal_type, api.content.get_uuid(obj))
        path = "/".join(obj.getPhysicalPath())
        return uuid, path

    def index(self, obj, attributes=None):
        """queue an index operation for the given object and attributes"""
        if not self.active:
            return
        actions = self.actions
        uuid, path = self._uuid_path(obj)
        actions.uuid_path[uuid] = path
        if self.rebuild:
            # During rebuild we index everything
            attributes = self.all_attributes
            is_reindex = False
        else:
            attributes = set(attributes) if attributes else set()
            is_reindex = bool(attributes) and attributes != self.all_attributes
        data = self.get_data(uuid, attributes)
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
        actions.uuid_path[uuid] = path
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
        """Transaction commit."""
        if not self.active:
            return
        actions = self.actions
        items = len(actions) if actions else 0
        if self.ts_client and items:
            ts_data = {}
            for action, uuid, payload in actions.all():
                if action == "delete":
                    # A delete only needs the document id.
                    ts_data.setdefault(action, []).append(uuid)
                    continue
                payload = self._prepare_for_typesense(uuid, payload)
                ts_data.setdefault(action, []).append(payload)
            log.debug("commit_ts actions: %r", sorted(ts_data))
            try:
                if "index" in ts_data:
                    self.ts_index(ts_data["index"])
                if "update" in ts_data:
                    self.ts_update(ts_data["update"])
                if "delete" in ts_data:
                    self.ts_delete(ts_data["delete"])
            except INDEXING_BACKEND_ERRORS as exc:
                # This runs inside the transaction that is committing the
                # user's content. A search-backend failure must not abort it:
                # log it so the missed update can be reconciled by a reindex.
                log.error(
                    "Typesense indexing failed during commit; content was "
                    "saved but is not reflected in the search index. "
                    "Reason: %r",
                    exc,
                )
        self._clean_up()

    def _prepare_for_typesense(self, uuid, payload):
        """
        """
        if "id" in payload:
            plone_id = payload["id"]
            payload["plone_id"] = plone_id
        payload["id"] = uuid
        return payload

    def abort(self):
        """called if processing of the queue needs to be aborted"""
        log.debug("abort()")
        self._clean_up()

