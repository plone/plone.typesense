import typesense
try:
    from plone.restapi.services import Service
except ImportError:
    Service = object
from plone.typesense import log
from plone.typesense import maintenance
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from zope.component import getUtility


class TypesenseInfo(Service):
    """GET @typesense-info — connection status, collection info, doc counts."""

    def reply(self):
        ts_connector = getUtility(ITypesenseConnector)

        result = {
            "@id": f"{self.context.absolute_url()}/@typesense-info",
            "enabled": ts_connector.enabled,
            "connection": None,
            "collection": None,
        }

        if not ts_connector.enabled:
            result["connection"] = {"status": "disabled"}
            return result

        # Test connection
        try:
            ts_client = ts_connector.get_client()
            healthy = ts_client.operations.is_healthy()
            result["connection"] = {
                "status": "ok" if healthy else "unhealthy",
                "host": ts_connector.get_host,
                "port": ts_connector.get_port,
                "protocol": ts_connector.get_protocol,
            }
        except (typesense.exceptions.TypesenseClientError, ConnectionError, TimeoutError) as e:
            result["connection"] = {
                "status": "error",
                "message": str(e),
            }
            return result

        # Collection info
        collection_name = ts_connector.collection_base_name
        try:
            collection_info = ts_client.collections[collection_name].retrieve()
            result["collection"] = {
                "name": collection_name,
                "num_documents": collection_info.get("num_documents", 0),
                "fields": collection_info.get("fields", []),
                "default_sorting_field": collection_info.get(
                    "default_sorting_field", ""
                ),
            }
            # Try to get the aliased collection name
            try:
                aliased_name = ts_connector._get_current_aliased_collection_name()
                if aliased_name:
                    result["collection"]["aliased_name"] = aliased_name
            except (typesense.exceptions.TypesenseClientError, ConnectionError, TimeoutError):
                pass
        except (typesense.exceptions.TypesenseClientError, ConnectionError, TimeoutError) as e:
            result["collection"] = {
                "name": collection_name,
                "status": "not_found",
                "message": str(e),
            }

        return result


class TypesenseExtractData(Service):
    """GET @typesense-extractdata — extract indexable data for a given object."""

    def reply(self):
        uid = self.request.get("uid", "").strip()
        if not uid:
            self.request.response.setStatus(400)
            return {
                "error": {
                    "type": "BadRequest",
                    "message": "Missing required 'uid' query parameter.",
                }
            }

        from plone.typesense.queueprocessor import IndexProcessor

        processor = IndexProcessor()
        try:
            data = processor.get_data(uid)
        except Exception as e:  # noqa: BLE001
            log.exception(f"Error extracting data for UID {uid}")
            self.request.response.setStatus(500)
            return {
                "error": {
                    "type": "InternalServerError",
                    "message": str(e),
                }
            }

        if not data:
            self.request.response.setStatus(404)
            return {
                "error": {
                    "type": "NotFound",
                    "message": f"No data could be extracted for UID '{uid}'. "
                    "Object may not exist or has no indexable data.",
                }
            }

        data["id"] = uid
        return {
            "@id": f"{self.context.absolute_url()}/@typesense-extractdata",
            "uid": uid,
            "data": data,
        }


class _MaintenanceService(Service):
    """A POST endpoint running one bulk Typesense operation.

    All three used to carry their own copy of the reindex and UID-diff loops;
    they now share plone.typesense.maintenance with the browser views.
    """

    #: The endpoint name, used in the @id of the reply.
    name = ""

    def run(self, connector):
        raise NotImplementedError

    def reply(self):
        connector = getUtility(ITypesenseConnector)
        if not connector.enabled:
            self.request.response.setStatus(400)
            return {
                "error": {
                    "type": "BadRequest",
                    "message": "Typesense integration is not enabled.",
                }
            }
        try:
            results = self.run(connector)
        except (
            typesense.exceptions.TypesenseClientError,
            ConnectionError,
            TimeoutError,
        ) as exc:
            log.exception("Error during %s", self.name)
            self.request.response.setStatus(500)
            return {
                "error": {
                    "type": "InternalServerError",
                    "message": str(exc),
                }
            }
        return {
            "@id": f"{self.context.absolute_url()}/{self.name}",
            "status": "ok",
            **results,
        }


class TypesenseConvert(_MaintenanceService):
    """POST @typesense-convert - clear and recreate collection, then reindex."""

    name = "@typesense-convert"

    def run(self, connector):
        return maintenance.reindex_site(connector, clear=True)


class TypesenseRebuild(_MaintenanceService):
    """POST @typesense-rebuild - full reindex of all content."""

    name = "@typesense-rebuild"

    def run(self, connector):
        return maintenance.reindex_site(connector)


class TypesenseSync(_MaintenanceService):
    """POST @typesense-sync - repair drift between the catalog and Typesense."""

    name = "@typesense-sync"

    def run(self, connector):
        return maintenance.synchronize(connector)
