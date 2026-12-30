import json
import re
import threading
from contextlib import contextmanager
from time import monotonic

import httpx
from zope.interface import Interface, implementer

import typesense
from plone import api
from plone.typesense import _, log
from plone.typesense.catalogindex import replaced_indexes
from plone.typesense.credentials import numbered, site_credentials
from plone.typesense.filters import TypesenseFilterBuilder
from plone.typesense.mapping import MappingAdapter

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
        return f"<TypesenseError {self.reason!r} {self.exit_status}>"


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
        except Exception:
            return False

    def _site_credentials(self):
        return site_credentials("/".join(api.portal.get().getPhysicalPath()))

    def _credentials(self):
        credentials = self._site_credentials()
        if credentials is None:
            raise TypesenseError(_("Typesense is not configured for this site."))
        return credentials

    @property
    def configured(self):
        return self._site_credentials() is not None

    @property
    def search_key(self):
        return self._credentials().get("search_key")

    @property
    def collection_base_name(self):
        return self._credentials()["alias"]

    def _setting(self, name, default):
        """One control panel record, falling back to ``default``."""
        try:
            value = api.portal.get_registry_record(f"plone.typesense.typesense_controlpanel.{name}")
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
    def get_timeout(self):
        return self._setting("timeout", DEFAULT_TIMEOUT_SECONDS)

    @property
    def get_ts_schema(self):
        schema = self._setting("ts_schema", {})
        # References allow cross-site joins and cascading deletes. Embeds can call remote APIs.
        if any({"reference", "embed"} & field.keys() for field in schema.get("fields", [])):
            raise TypesenseError(_("Unsupported Typesense schema."))
        return schema

    def get_client(self):
        """Return the Typesense client of this thread for the current settings.

        The client does its own failover across ``nodes`` and its own retries,
        which is why the resilience settings belong here rather than in
        wrapper code.
        """
        credentials = self._credentials()
        config = {
            "nodes": credentials["nodes"],
            "api_key": credentials["index_key"],
            "connection_timeout_seconds": int(self.get_timeout) or DEFAULT_TIMEOUT_SECONDS,
            "num_retries": self.get_num_retries,
            "retry_interval_seconds": self.get_retry_interval_seconds,
            "healthcheck_interval_seconds": self.get_healthcheck_interval_seconds,
        }
        client = getattr(self.data, "client", None)
        if client is None or self.data.config != config or self.data.credentials != credentials:
            client = self.data.client = typesense.Client(config)
            self.data.config = config
            self.data.credentials = credentials
            self.data.alias_client = None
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
        try:
            target = self._get_current_aliased_collection_name()
            self._collection_exists(target or self._get_next_aliased_collection_name())
        except typesense.exceptions.RequestUnauthorized as exc:
            raise TypesenseError(_("Unauthorized - Your API key is wrong.")) from exc
        except NO_ANSWER as exc:
            raise TypesenseUnavailable from exc

    def _aliases(self):
        # Typesense 30.2 does not scope alias management to a key's collections.
        self.get_client()
        if self.data.alias_client is None:
            config = {**self.data.config, "api_key": self.data.credentials["alias_key"]}
            self.data.alias_client = typesense.Client(config)
        return self.data.alias_client.aliases

    def _owned(self, name):
        alias = self.collection_base_name
        if not isinstance(name, str) or not re.fullmatch(numbered(alias), name):
            raise TypesenseError(_("Unexpected Typesense collection."))
        return name

    def _get_current_aliased_collection_name(self) -> str | None:
        name = self.collection_base_name
        try:
            alias = self._aliases()[name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            return None
        if alias.get("name") != name:
            raise TypesenseError(_("Unexpected Typesense collection."))
        return self._owned(alias.get("collection_name"))

    @property
    def current_collection(self):
        name = self._get_current_aliased_collection_name()
        if not name:
            raise TypesenseError(_("Typesense collection not found."))
        # A numbered alias would redirect even a collection-restricted data key.
        try:
            self._aliases()[name].retrieve()
        except typesense.exceptions.ObjectNotFound:
            return name
        raise TypesenseError(_("Unexpected Typesense collection."))

    @property
    def documents(self):
        return self.get_client().collections[self.current_collection].documents

    def _collection_exists(self, name):
        try:
            schema = self.get_client().collections[self._owned(name)].retrieve()
        except typesense.exceptions.ObjectNotFound:
            return False
        if schema.get("name") != name:
            raise TypesenseError(_("Unexpected Typesense collection."))
        return True

    def _get_next_aliased_collection_name(self, aliased_index_name: str | None = None) -> str:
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
            collection = self.init_collection()
        documents = self.get_client().collections[self._owned(collection)].documents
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
            for obj, result in zip(objects, results, strict=True)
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
        if not uids:
            return
        collection = self.current_collection if collection is None else self._owned(collection)
        documents = self.get_client().collections[collection].documents
        for start in range(0, len(uids), MAX_IDS_IN_URL):
            batch = uids[start : start + MAX_IDS_IN_URL]
            log.debug("Delete %s from collection '%s'.", batch, collection)
            documents.delete({"filter_by": TypesenseFilterBuilder().equals("id", batch).build()})

    def clear(self) -> None:
        """Drop all documents and start with an empty collection."""
        self.use_collection(self.create_collection())

    def init_collection(self) -> str:
        """Create the collection if it does not exist yet."""
        name = self._get_current_aliased_collection_name()
        if not name or not self._collection_exists(name):
            name = self.create_collection()
            self.use_collection(name)
        return name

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
        if name != self._get_next_aliased_collection_name(previous) or not self._collection_exists(
            name
        ):
            raise TypesenseError(_("Unexpected Typesense collection."))
        self._aliases().upsert(self.collection_base_name, {"collection_name": name})
        log.info("'%s' uses the collection '%s' now.", self.collection_base_name, name)
        if previous not in (None, name) and self.current_collection == name:
            self._drop_collection(previous)

    def remove_collection(self):
        target = self._get_current_aliased_collection_name()
        if target and self._collection_exists(target):
            self._aliases()[self.collection_base_name].delete()
            self._drop_collection(target)

    def _drop_collection(self, name: str) -> bool:
        if not self._collection_exists(name):
            return False
        try:
            self.get_client().collections[name].delete()
        except typesense.exceptions.ObjectNotFound:
            return False
        return True
