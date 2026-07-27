import json
import threading

import typesense
from plone import api
from plone.typesense import _, log
from plone.typesense.filters import TypesenseFilterBuilder
from zope.interface import Interface, implementer


class TypesenseError(Exception):
    def __init__(self, reason, exit_status=1):
        self.reason = reason
        self.exit_status = exit_status

    def __str__(self):
        return "<TypesenseError %r %d>" % (self.reason, self.exit_status)


class ITypesenseConnector(Interface):
    """Marker for TypesenseConnector"""


@implementer(ITypesenseConnector)
class TypesenseConnector:
    """Typesense connection utility"""

    def __init__(self):
        self.data = threading.local()
        self.data.client = None

    @property
    def enabled(self):
        try:
            return api.portal.get_registry_record(
                "plone.typesense.typesense_controlpanel.enabled"
            )
        except (api.exc.InvalidParameterError, Exception):
            return False

    @property
    def collection_base_name(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.collection"
        )

    @property
    def get_api_key(self):
        try:
            return api.portal.get_registry_record(
                "plone.typesense.typesense_controlpanel.api_key"
            )
        except api.exc.InvalidParameterError as e:
            log.warn(f"could not load Typesense API key from registry: {e}")
            return

    @property
    def get_timeout(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.timeout"
        )

    @property
    def get_host(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.host"
        )

    @property
    def get_port(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.port"
        )

    @property
    def get_protocol(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.protocol"
        )

    @property
    def get_ts_schema(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.ts_schema"
        )

    def get_client(self):
        """ """
        client = getattr(self.data, "client", None)
        if client:
            return client
        api_key = self.get_api_key
        if not api_key:
            raise ValueError(_("No Typesense API key(s) configured"))
        connection_timeout = self.get_timeout
        ts_host = self.get_host
        ts_port = self.get_port
        ts_protocol = self.get_protocol
        self.data.client = typesense.Client(
            {
                "nodes": [
                    {
                        "host": ts_host,  # For Typesense Cloud use xxx.a1.typesense.net
                        "port": int(ts_port),  # For Typesense Cloud use 443
                        "protocol": ts_protocol,  # For Typesense Cloud use https
                    }
                ],
                "api_key": api_key,
                "connection_timeout_seconds": int(connection_timeout) or 300,
            }
        )
        return self.data.client

    def test_connection(self):
        ts = self.get_client()
        try:
            ts.collections.retrieve()
        except typesense.exceptions.ObjectNotFound as exc:
            raise TypesenseError(
                _("Not Found - The requested resource is not found.")
            ) from exc
        except typesense.exceptions.RequestUnauthorized as exc:
            raise TypesenseError(_("Unauthorized - Your API key is wrong.")) from exc
        except typesense.exceptions.TypesenseClientError as exc:
            raise TypesenseError(_("Unable to connect :") + "\n\n" + repr(exc)) from exc
        except Exception as exc:  # noQA - a bad host/port never reaches the API
            raise TypesenseError(_("Unable to connect :") + "\n\n" + repr(exc)) from exc

    def _get_current_aliased_collection_name(self) -> str | None:
        """Get the current aliased index name if any"""
        ts = self.get_client()
        try:
            alias = ts.aliases[self.collection_base_name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            return None
        if "collection_name" in alias:
            return alias["collection_name"]
        return None

    def _get_next_aliased_collection_name(
        self, aliased_index_name: str | None = None
    ) -> str:
        """Get the next aliased index name

        The next aliased collection name is based on the current aliased collection name.
        It's the current aliased collection name incremented by 1.

        :param aliased_index_name: the current aliased index name
        :return: the next aliased index name
        """
        next_version = 1
        if aliased_index_name:
            next_version = int(aliased_index_name.split("-")[-1]) + 1
        return f"{self.collection_base_name}-{next_version}"

    def _ensure_collection(self) -> None:
        """Ensure the collection exists, creating it if necessary."""
        ts = self.get_client()
        try:
            ts.collections[self.collection_base_name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            log.info(f"Collection '{self.collection_base_name}' not found, initializing.")
            self.init_collection()

    def update(self, objects) -> None:
        """Apply a partial update to each of the given documents.

        Each object carries only the fields that changed, so this cannot go
        through import_(): a bulk emplace would replace the whole document and
        drop everything the caller did not send.
        """
        if not objects:
            return
        self._ensure_collection()
        ts = self.get_client()
        documents = ts.collections[self.collection_base_name].documents
        for obj in objects:
            log.debug("Update document %s", obj.get("id"))
            documents.update(
                obj,
                {"filter_by": TypesenseFilterBuilder().equals("id", obj["id"]).build()},
            )

    def index(self, objects) -> None:
        """Index the given documents in one bulk request."""
        if not objects:
            return
        self._ensure_collection()
        ts = self.get_client()
        payload = "\n".join(json.dumps(obj) for obj in objects)
        log.debug(
            "Bulk import %d objects into '%s'.",
            len(objects),
            self.collection_base_name,
        )
        results = ts.collections[self.collection_base_name].documents.import_(
            payload, {"action": "emplace"}
        )
        for obj, result in zip(objects, self._import_results(results)):
            if not result.get("success", False):
                # One rejected document must not lose the rest of the batch,
                # but it does have to be visible: a 400 here means the data
                # does not match the collection schema.
                log.error(
                    "Typesense rejected document %s: %s",
                    obj.get("id"),
                    result.get("error", result),
                )

    @staticmethod
    def _import_results(results):
        """Normalise the several shapes import_() can return.

        The client returns a JSONL string on some versions and an already
        parsed list on others.
        """
        if isinstance(results, str):
            results = [line for line in results.split("\n") if line.strip()]
        parsed = []
        for entry in results or []:
            if isinstance(entry, str):
                try:
                    entry = json.loads(entry)
                except ValueError:
                    entry = {"success": False, "error": entry}
            parsed.append(entry if isinstance(entry, dict) else {"success": False})
        return parsed

    def delete(self, uids) -> None:
        """Delete the documents with the given ids from the collection."""
        uids = [uid for uid in uids if uid]
        if not uids:
            return
        ts = self.get_client()
        log.debug(
            "Delete uids: %s from collection '%s'.",
            ", ".join(uids),
            self.collection_base_name,
        )
        ts.collections[self.collection_base_name].documents.delete(
            {"filter_by": TypesenseFilterBuilder().equals("id", uids).build()}
        )

    def clear(self) -> None:
        """ """
        ts = self.get_client()
        collection_name = (
            self._get_current_aliased_collection_name() or self.collection_base_name
        )
        log.info(f"Clear current_aliased_collection_name '{collection_name}'.")
        try:
            ts.collections[collection_name].delete()
        except typesense.exceptions.ObjectNotFound:
            log.info(f"Collection '{collection_name}' does not exist, skipping delete.")
        self.init_collection()

    def _sanitize_schema_fields(self, schema: dict) -> None:
        """Ensure every field in the schema has a 'type' key.

        Existing installations may have registry data with fields missing the
        required 'type' property (e.g. cmf_uid).  This adds 'type': 'auto' as
        a safe default so Typesense does not reject the schema with a 400.
        """
        for field in schema.get("fields", []):
            if "name" in field and "type" not in field:
                log.warning(
                    "Field '%s' in Typesense schema is missing 'type', "
                    "defaulting to 'auto'.",
                    field["name"],
                )
                field["type"] = "auto"

    def init_collection(self) -> None:
        ts = self.get_client()
        try:
            ts.collections[self.collection_base_name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            # To allow rolling updates, we work with index aliases
            aliased_index_name = self._get_next_aliased_collection_name()
            # index_name / collection_name is part of the schema defined in
            # self._index_config
            index_config = self.get_ts_schema
            index_config.update(
                {
                    "name": aliased_index_name,
                }
            )
            self._sanitize_schema_fields(index_config)
            log.info(f"Create aliased_index_name '{aliased_index_name}'...")
            ts.collections.create(index_config)
            log.info(
                f"Set collection alias '{self.collection_base_name}' >> aliased_index_name "
                f"'{aliased_index_name}'."
            )
            ts.aliases.upsert(
                self.collection_base_name, {"collection_name": aliased_index_name}
            )

    # def each(self) -> Iterator[dict[str, Any]]:
    #     """ """
    #     ts = self.get_client()
    #     res = ts.collections[self._index_name].documents.search(
    #         {
    #             "q": "*",
    #         }
    #     )
    #     if not res:
    #         # eg: empty index
    #         return
    #     hits = res["hits"]["documents"]
    #     for hit in hits:
    #         yield hit
