from contextlib import contextmanager
from time import monotonic

import httpx
import json
import os
import threading

import typesense
from plone import api
from plone.typesense import _, log
from plone.typesense.catalogindex import replaced_indexes
from plone.typesense.filters import TypesenseFilterBuilder
from plone.typesense.mapping import MappingAdapter
from zope.interface import Interface, implementer


#: Seconds, not milliseconds — it is passed straight to the client as
#: ``connection_timeout_seconds``.
DEFAULT_TIMEOUT_SECONDS = 10


#: Typesense rejects a URL with more than 4000 characters.
MAX_IDS_IN_URL = 50

#: Characters in one import request.  The text of 100 PDF files can have more than 60 MB, and a busy
#: Typesense would not store that within the timeout.
MAX_REQUEST_SIZE = 5_000_000


class TypesenseError(Exception):
    def __init__(self, reason, exit_status=1):
        self.reason = reason
        self.exit_status = exit_status

    def __str__(self):
        return "<TypesenseError %r %d>" % (self.reason, self.exit_status)


class TypesenseUnavailable(TypesenseError):
    """Typesense did not answer a moment ago."""

    def __init__(self):
        super().__init__("Typesense did not answer a moment ago")


#: What the client raises if Typesense cannot be reached or is not ready.  OSError would be
#: wrong here, all errors of the client inherit from it.
NO_ANSWER = (
    httpx.TransportError,
    typesense.exceptions.HTTPStatus0Error,
    typesense.exceptions.ServiceUnavailable,
    typesense.exceptions.Timeout,
)

#: All failures that Typesense is to blame for, any other exception is a bug in Plone.
BACKEND_ERRORS = (
    TypesenseError,
    httpx.HTTPError,
    typesense.exceptions.TypesenseClientError,
)

#: How long to do without Typesense after it did not answer, in seconds.
PAUSE_AFTER_FAILURE = 10


def decode_export(exported):
    """Yield the documents of an export one by one.

    ``str.splitlines`` would also split at separators within a value, such as U+2028.
    """
    start = 0
    while start < len(exported):
        end = exported.find("\n", start)
        end = len(exported) if end == -1 else end
        if end > start:
            yield json.loads(exported[start:end])
        start = end + 1


class ITypesenseConnector(Interface):
    """Marker for TypesenseConnector"""


@implementer(ITypesenseConnector)
class TypesenseConnector:
    """Typesense connection utility"""

    def __init__(self):
        self.data = threading.local()
        self._unavailable = None

    @property
    def enabled(self):
        """Whether to use Typesense, which cannot be off while it has the only copy of an index."""
        try:
            return bool(
                api.portal.get_registry_record("plone.typesense.typesense_controlpanel.enabled")
                or replaced_indexes(api.portal.get_tool("portal_catalog"))
            )
        except Exception:  # NOQA W0703 - no site, or the add-on is not installed
            return False

    @property
    def collection_base_name(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.collection"
        )

    @property
    def get_api_key(self):
        """The admin API key, from the registry or the environment.

        ``TYPESENSE_API_KEY`` wins when the control panel leaves it blank, so
        a key never has to be committed to a GenericSetup profile.
        """
        try:
            key = api.portal.get_registry_record(
                "plone.typesense.typesense_controlpanel.api_key"
            )
        except api.exc.InvalidParameterError as e:
            log.warning(f"could not load Typesense API key from registry: {e}")
            key = None
        return key or os.environ.get("TYPESENSE_API_KEY") or None

    def _setting(self, name, default):
        """One control panel record, falling back to ``default``."""
        try:
            value = api.portal.get_registry_record(
                f"plone.typesense.typesense_controlpanel.{name}"
            )
        except (api.exc.InvalidParameterError, KeyError):
            return default
        return default if value is None else value

    @property
    def get_num_retries(self):
        """How many times the client retries a failed request."""
        return int(self._setting("num_retries", 3))

    @property
    def get_retry_interval_seconds(self):
        """How long the client waits between retries."""
        return float(self._setting("retry_interval_seconds", 1.0))

    @property
    def get_healthcheck_interval_seconds(self):
        """How long a node stays marked unhealthy before being retried."""
        return int(self._setting("healthcheck_interval_seconds", 60))

    @property
    def get_additional_nodes(self):
        return self._setting("additional_nodes", "") or ""

    def _parse_additional_nodes(self):
        """Parse the extra cluster nodes, one ``host:port:protocol`` per line.

        A malformed line is skipped with a warning rather than taken as a
        reason to refuse the whole connection: losing one node of a cluster
        must not take the site's search offline.
        """
        nodes = []
        for line in self.get_additional_nodes.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(":")]
            if len(parts) != 3 or not all(parts):
                log.warning(
                    "Ignoring malformed Typesense node %r: expected "
                    "host:port:protocol.",
                    line,
                )
                continue
            host, port, protocol = parts
            try:
                port = int(port)
            except ValueError:
                log.warning(
                    "Ignoring Typesense node %r: %r is not a port number.",
                    line,
                    port,
                )
                continue
            nodes.append({"host": host, "port": port, "protocol": protocol})
        return nodes

    def _connection_setting(self, name, env_var, default):
        """A connection setting: registry first, then environment, then default.

        The environment fallback is what makes a container image work with no
        GenericSetup profile of its own.
        """
        return self._setting(name, "") or os.environ.get(env_var) or default

    @property
    def get_timeout(self):
        return self._setting("timeout", DEFAULT_TIMEOUT_SECONDS)

    @property
    def get_host(self):
        return self._connection_setting("host", "TYPESENSE_HOST", "localhost")

    @property
    def get_port(self):
        return self._connection_setting("port", "TYPESENSE_PORT", "8108")

    @property
    def get_protocol(self):
        return self._connection_setting("protocol", "TYPESENSE_PROTOCOL", "http")

    @property
    def get_ts_schema(self):
        return api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.ts_schema"
        )

    def get_client(self):
        """Return the Typesense client of this thread for the current settings.

        The client does its own failover across ``nodes`` and its own retries,
        which is why the resilience settings belong here rather than in
        wrapper code.
        """
        api_key = self.get_api_key
        if not api_key:
            raise ValueError(_("No Typesense API key(s) configured"))
        nodes = [
            {
                "host": self.get_host,  # Typesense Cloud: xxx.a1.typesense.net
                "port": int(self.get_port),  # Typesense Cloud: 443
                "protocol": self.get_protocol,  # Typesense Cloud: https
            }
        ]
        nodes.extend(self._parse_additional_nodes())
        config = {
            "nodes": nodes,
            "api_key": api_key,
            "connection_timeout_seconds": int(self.get_timeout) or DEFAULT_TIMEOUT_SECONDS,
            "num_retries": self.get_num_retries,
            "retry_interval_seconds": self.get_retry_interval_seconds,
            "healthcheck_interval_seconds": self.get_healthcheck_interval_seconds,
        }
        client = getattr(self.data, "client", None)
        if client is None or self.data.config != config:
            client = self.data.client = typesense.Client(config)
            self.data.config = config
        return client

    @contextmanager
    def request(self):
        """Yield the client, and give up at once if Typesense did not answer a moment ago.

        The client repeats a failed request for some seconds.  Without this, every search of a
        page and every change would wait for that during an outage.
        """
        client = self.get_client()
        config = self.data.config
        if self._unavailable:
            failed_config, until = self._unavailable
            if failed_config == config and monotonic() < until:
                raise TypesenseUnavailable
        try:
            yield client
        except NO_ANSWER:
            self._unavailable = (config, monotonic() + PAUSE_AFTER_FAILURE)
            raise
        self._unavailable = None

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

    def update(self, objects) -> list:
        """Change only the given fields of the documents, a field with None is removed.

        Returns the ids that Typesense does not have or did not change, those need a full index.
        """
        failures = self._import(objects, "update")
        self._log_rejected(failure for failure in failures if failure[1].get("code") != 404)
        return [uid for uid, _result in failures]

    def index(self, objects, collection=None) -> list:
        """Add the documents or replace them, and return the ids that were not stored."""
        failures = self._import(objects, "upsert", collection)
        self._log_rejected(failures)
        return [uid for uid, _result in failures]

    @staticmethod
    def _log_rejected(failures):
        for uid, result in failures:
            log.error("Typesense rejected document %s: %s", uid, result.get("error", result))

    def _import(self, objects, action, collection=None) -> list:
        """Send all documents and return ``(id, result)`` of the failures."""
        if not objects:
            return []
        if collection is None:
            self._ensure_collection()
            collection = self.collection_base_name
        documents = self.get_client().collections[collection].documents
        log.debug("Bulk %s of %d documents.", action, len(objects))
        results = []
        for lines in self._split_requests(map(json.dumps, objects)):
            # The filters use the exact keys: a readable value of another type can be dropped.
            response = documents.import_(
                "\n".join(lines), {"action": action, "dirty_values": "coerce_or_drop"}
            )
            answers = self._import_results(response)
            if len(answers) != len(lines):
                # The answers have no ids, so nobody knows which document has none.
                error = f"{len(answers)} answers for {len(lines)} documents"
                answers = [{"success": False, "error": error}] * len(lines)
            results += answers
        return [
            (obj["id"], result)
            for obj, result in zip(objects, results)
            if not result.get("success", False)
        ]

    @staticmethod
    def _split_requests(documents):
        """Yield as many documents at once as fit into a request, but at least one."""
        lines, size = [], 0
        for line in documents:
            if lines and size + len(line) > MAX_REQUEST_SIZE:
                yield lines
                lines, size = [], 0
            lines.append(line)
            size += len(line)
        if lines:
            yield lines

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

    def delete(self, uids, collection=None) -> None:
        """Delete the documents with the given ids from the collection."""
        uids = [uid for uid in uids if uid]
        collection = collection or self.collection_base_name
        documents = self.get_client().collections[collection].documents
        for start in range(0, len(uids), MAX_IDS_IN_URL):
            batch = uids[start : start + MAX_IDS_IN_URL]
            log.debug("Delete %s from collection '%s'.", batch, collection)
            documents.delete({"filter_by": TypesenseFilterBuilder().equals("id", batch).build()})

    def clear(self) -> None:
        """Drop all documents and start with an empty collection."""
        self.use_collection(self.create_collection())

    def init_collection(self) -> None:
        """Create the collection if it does not exist yet."""
        try:
            self.get_client().collections[self.collection_base_name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            self.use_collection(self.create_collection())

    def create_collection(self) -> str:
        """Create an empty collection with the current schema that no search uses yet."""
        collections = self.get_client().collections
        name = self._get_next_aliased_collection_name(self._get_current_aliased_collection_name())
        mapping = MappingAdapter(api.portal.get_tool("portal_catalog"))
        schema = mapping.get_schema(name, self.get_ts_schema)
        if self._drop_collection(name):
            log.info("Dropped '%s', which an interrupted rebuild has left behind.", name)
        collections.create(schema)
        return name

    def use_collection(self, name: str) -> None:
        """Let all searches and changes use this collection, and drop the previous one."""
        previous = self._get_current_aliased_collection_name()
        if previous is None:
            # An alias has no effect as long as a collection has the same name.
            self._drop_collection(self.collection_base_name)
        self.get_client().aliases.upsert(self.collection_base_name, {"collection_name": name})
        log.info("'%s' uses the collection '%s' now.", self.collection_base_name, name)
        if previous not in (None, name):
            self._drop_collection(previous)

    def _drop_collection(self, name: str) -> bool:
        try:
            self.get_client().collections[name].delete()
        except typesense.exceptions.ObjectNotFound:
            return False
        return True
