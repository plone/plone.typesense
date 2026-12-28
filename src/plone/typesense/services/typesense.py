try:
    from plone.restapi.services import Service
except ImportError:
    Service = object
from plone.protect.interfaces import IDisableCSRFProtection
from plone.typesense import log
from plone.typesense import maintenance
from plone.typesense.errors import get_error_text
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from zope.component import getUtility
from zope.interface import alsoProvides


class _TypesenseService(Service):
    """Base for this package's REST endpoints.

    plone.restapi's Service takes context and request from the publisher, so
    the class itself has no __init__ and cannot be constructed directly. That
    makes it awkward to call from anything other than a request — an upgrade
    step, or a test — so this adds one.
    """

    def __init__(self, context, request):
        self.context = context
        self.request = request


class TypesenseInfo(_TypesenseService):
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
        except Exception as e:  # noQA - report any failure, do not raise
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
            except Exception:  # noQA - the alias is optional information
                pass
        except Exception as e:  # noQA - a missing collection is reportable
            result["collection"] = {
                "name": collection_name,
                "status": "not_found",
                "message": str(e),
            }

        return result


class TypesenseExtractData(_TypesenseService):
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


class _MaintenanceService(_TypesenseService):
    """A POST endpoint running one bulk Typesense operation.

    All three used to carry their own copy of the reindex and UID-diff loops;
    they now share plone.typesense.maintenance with the browser views.
    """

    #: The endpoint name, used in the @id of the reply.
    name = ""

    #: The REST response uses ``*_count`` names; maintenance uses the short
    #: ones. Translating here keeps the published API stable.
    RESULT_KEYS = {
        "indexed": "indexed_count",
        "deleted": "deleted_count",
        "missing": "missing_count",
        "outdated": "outdated_count",
        "orphans": "orphan_count",
        "failed": "failed_count",
    }

    def run(self, connector):
        raise NotImplementedError

    def reply(self):
        # A form on another website cannot set the Accept header that leads here.
        alsoProvides(self.request, IDisableCSRFProtection)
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
        except Exception as exc:  # noQA - the endpoint reports, never 500s raw
            # Not just typesense's own exceptions: an unreachable host fails
            # in the HTTP layer, well before the client can classify it.
            log.exception("Error during %s", self.name)
            self.request.response.setStatus(500)
            return {
                "error": {
                    "type": "InternalServerError",
                    "message": get_error_text(exc, self.request),
                }
            }
        reply = {
            "@id": f"{self.context.absolute_url()}/{self.name}",
            "status": "incomplete" if results.get("failed") else "ok",
        }
        for key, value in results.items():
            reply[self.RESULT_KEYS.get(key, key)] = value
        return reply


class TypesenseConvert(_MaintenanceService):
    """POST @typesense-convert - clear and recreate collection, then reindex."""

    name = "@typesense-convert"

    def run(self, connector):
        return maintenance.rebuild(connector)


class TypesenseRebuild(_MaintenanceService):
    """POST @typesense-rebuild - full reindex of all content."""

    name = "@typesense-rebuild"

    def run(self, connector):
        return maintenance.rebuild(connector)


class TypesenseSync(_MaintenanceService):
    """POST @typesense-sync - repair drift between the catalog and Typesense."""

    name = "@typesense-sync"

    def run(self, connector):
        return maintenance.synchronize(connector)
