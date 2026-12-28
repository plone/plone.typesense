"""A minimal in-process Typesense-protocol server for integration tests.

This implements the subset of the Typesense HTTP API that
``plone.typesense`` talks to, and records every request it receives so
tests can assert on exactly what Plone sent over the wire.

It is deliberately a real HTTP server rather than a mock object: it
exercises the actual ``typesense`` Python client, its URL construction,
its JSON encoding and its error handling, which is where several
integration bugs live.

Usage::

    server = FakeTypesenseServer()
    server.start()
    ...
    server.stop()

``server.documents`` maps collection name -> {doc id: document}.
``server.requests`` is the ordered list of ``(method, path, body)``.
"""

import json
import re
import socket
import threading
import unicodedata
from collections import Counter
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs
from urllib.parse import unquote
from urllib.parse import urlparse


class _Handler(BaseHTTPRequestHandler):
    """Route Typesense API calls to the owning FakeTypesenseServer."""

    protocol_version = "HTTP/1.1"

    # Otherwise the body waits 40 ms for the client to acknowledge the headers.
    disable_nagle_algorithm = True

    # Silence per-request logging to stderr during test runs.
    def log_message(self, format, *args):  # noqa: A002
        pass

    @property
    def state(self):
        return self.server.state

    def setup(self):
        super().setup()
        self.state.track_connection(self.connection)

    def finish(self):
        self.state.forget_connection(self.connection)
        super().finish()

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return None
        return self.rfile.read(length).decode("utf-8")

    def _send(self, status, payload, raw=False):
        body = payload if raw else json.dumps(payload)
        body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        body = self._read_body()
        self.state.record(method, path, body, params)
        try:
            status, payload, raw = self.state.handle(method, path, body, params)
        except Exception as exc:  # pragma: no cover - defensive
            self._send(500, {"message": f"fake server error: {exc}"})
            return
        self._send(status, payload, raw=raw)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


class FakeTypesenseServer:
    """An in-process Typesense-compatible HTTP server."""

    def __init__(self, host="127.0.0.1", port=0, api_key="test-key"):
        self.host = host
        self._requested_port = port
        self.api_key = api_key
        self.collections = {}  # name -> schema dict
        self.documents = {}  # collection name -> {id: doc}
        self.aliases = {}  # alias name -> collection name
        self.requests = []  # (method, path, parsed body, query params)
        self.rejected = set()  # (import action, document id) that get an error
        self.unanswered = set()  # document ids that are not stored and get no answer
        self._httpd = None
        self._thread = None
        self._connections = set()
        self._connections_lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------

    def start(self):
        self._httpd = ThreadingHTTPServer((self.host, self._requested_port), _Handler)
        self._httpd.state = self
        self.port = self._httpd.server_address[1]
        # Come back on the same port after a stop(), so a test that takes a
        # node away and gives it back does not have to reconfigure the client.
        self._requested_port = self.port
        # stop() waits for the next poll, and nearly every test stops a server.
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, args=(0.01,), daemon=True
        )
        self._thread.start()
        return self

    @property
    def running(self):
        return self._httpd is not None

    def stop(self):
        """Take the node away, connections and all.

        Closing only the listening socket is not enough to simulate a node
        that has gone: the client keeps HTTP/1.1 connections alive, and a
        request on an already open one would still be answered by the
        handler thread.  A test that stops a node and sees it keep serving
        proves nothing, so every open connection is closed too.
        """
        if self._httpd is not None:
            self._httpd.shutdown()
            self._close_connections()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def track_connection(self, connection):
        with self._connections_lock:
            self._connections.add(connection)

    def forget_connection(self, connection):
        with self._connections_lock:
            self._connections.discard(connection)

    def _close_connections(self):
        with self._connections_lock:
            connections, self._connections = self._connections, set()
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass

    def reset(self):
        """Forget all state, keeping the server running."""
        self.collections.clear()
        self.documents.clear()
        self.aliases.clear()
        self.requests.clear()
        self.rejected.clear()
        self.unanswered.clear()

    def mirror(self, other):
        """Share collection state with ``other``, the way replicas do.

        Two nodes of a Typesense cluster answer for the same data, so a test
        that fails over from one to the other has to find the same documents
        on both.  Only the stored state is shared; ``requests`` stays per
        node, which is how a test tells which node served what.
        """
        self.collections = other.collections
        self.documents = other.documents
        self.aliases = other.aliases
        return self

    # -- introspection helpers used by tests --------------------------

    def record(self, method, path, body, params):
        try:
            parsed_body = json.loads(body) if body else None
        except ValueError:
            parsed_body = body
        self.requests.append((method, path, parsed_body, params))

    def resolve(self, name):
        """Resolve an alias to its backing collection name."""
        return self.aliases.get(name, name)

    def all_documents(self):
        """Return every stored document across all collections."""
        docs = []
        for collection_docs in self.documents.values():
            docs.extend(collection_docs.values())
        return docs

    def document_by_id(self, doc_id):
        for collection_docs in self.documents.values():
            if doc_id in collection_docs:
                return collection_docs[doc_id]
        return None

    def paths_for(self, method):
        return [path for m, path, _body, _params in self.requests if m == method]

    # -- request handling ---------------------------------------------

    def handle(self, method, path, body, params):
        """Return (status, payload, raw) for a Typesense API request."""
        segments = [s for s in path.split("/") if s]

        if segments == ["health"]:
            return 200, {"ok": True}, False

        if segments == ["debug"]:
            return 200, {"version": "fake"}, False

        if segments[:1] == ["aliases"]:
            return self._handle_alias(method, segments, body)

        if segments == ["multi_search"]:
            return self._handle_multi_search(json.loads(body))

        if segments[:1] == ["collections"]:
            return self._handle_collection(method, segments, body, params)

        return 404, {"message": f"Not Found: {path}"}, False

    def _handle_alias(self, method, segments, body):
        if len(segments) == 1:
            aliases = [
                {"name": name, "collection_name": target}
                for name, target in self.aliases.items()
            ]
            return 200, {"aliases": aliases}, False

        name = segments[1]
        if method == "PUT":
            payload = json.loads(body)
            self.aliases[name] = payload["collection_name"]
            return 200, {"name": name, **payload}, False
        if method == "GET":
            if name not in self.aliases:
                return 404, {"message": "Not Found"}, False
            return (
                200,
                {"name": name, "collection_name": self.aliases[name]},
                False,
            )
        if method == "DELETE":
            target = self.aliases.pop(name, None)
            return 200, {"name": name, "collection_name": target}, False
        return 405, {"message": "Method Not Allowed"}, False

    def _handle_collection(self, method, segments, body, params):
        # /collections
        if len(segments) == 1:
            if method == "GET":
                return 200, list(self.collections.values()), False
            if method == "POST":
                schema = json.loads(body)
                problem = validate_schema(schema)
                if problem:
                    return 400, {"message": problem}, False
                name = schema["name"]
                self.collections[name] = schema
                self.documents.setdefault(name, {})
                return 201, schema, False
            return 405, {"message": "Method Not Allowed"}, False

        name = self.resolve(segments[1])

        # /collections/{name}
        if len(segments) == 2:
            if method == "GET":
                if name not in self.collections:
                    return 404, {"message": "Not Found"}, False
                schema = dict(self.collections[name])
                schema["num_documents"] = len(self.documents.get(name, {}))
                return 200, schema, False
            if method == "DELETE":
                schema = self.collections.pop(name, None)
                self.documents.pop(name, None)
                if schema is None:
                    return 404, {"message": "Not Found"}, False
                return 200, schema, False
            return 405, {"message": "Method Not Allowed"}, False

        # /collections/{name}/documents...
        if segments[2] != "documents":
            return 404, {"message": "Not Found"}, False

        if name not in self.collections:
            return 404, {"message": "Not Found"}, False

        store = self.documents.setdefault(name, {})

        # /collections/{name}/documents/import
        if len(segments) == 4 and segments[3] == "import":
            action = (params.get("action") or ["create"])[0]
            return self._handle_import(store, body, self.collections[name], action)

        # /collections/{name}/documents/export
        if len(segments) == 4 and segments[3] == "export":
            return self._handle_export(store, params)

        # /collections/{name}/documents/search
        if len(segments) == 4 and segments[3] == "search":
            return self._handle_search(store, params)

        # /collections/{name}/documents/{id}
        if len(segments) == 4:
            doc_id = unquote(segments[3])
            if method == "GET":
                if doc_id not in store:
                    return 404, {"message": "Not Found"}, False
                return 200, store[doc_id], False
            if method == "DELETE":
                doc = store.pop(doc_id, None)
                if doc is None:
                    return 404, {"message": "Not Found"}, False
                return 200, doc, False
            return 405, {"message": "Method Not Allowed"}, False

        # /collections/{name}/documents
        if len(segments) == 3:
            if method == "POST":
                doc = json.loads(body)
                if not isinstance(doc, dict):
                    return (
                        400,
                        {"message": "Bad JSON: expected a document object"},
                        False,
                    )
                problem = validate_document(self.collections[name], doc)
                if problem:
                    return 400, {"message": problem}, False
                doc_id = str(doc.get("id", len(store)))
                doc["id"] = doc_id
                store[doc_id] = doc
                return 201, doc, False
            if method == "PATCH":
                return self._handle_update(store, body, params)
            if method == "DELETE":
                return self._handle_delete(store, params)
            return 405, {"message": "Method Not Allowed"}, False

        return 404, {"message": "Not Found"}, False

    def _handle_multi_search(self, body):
        """Answer each search on its own, an error does not affect the others."""
        results = []
        for search in body["searches"]:
            name = self.resolve(search["collection"])
            if name not in self.collections:
                results.append({"code": 404, "error": "Not found."})
                continue
            params = {key: [str(value)] for key, value in search.items()}
            store = self.documents.setdefault(name, {})
            status, payload, _raw = self._handle_search(store, params)
            if status != 200:
                payload = {"code": status, "error": payload["message"]}
            results.append(payload)
        return 200, {"results": results}, False

    def _handle_export(self, store, params):
        filter_by = (params.get("filter_by") or [""])[0]
        docs = [doc for doc in store.values() if evaluate_filter(filter_by, doc)]
        fields = _included_fields(params)
        return 200, "\n".join(
                json.dumps(_only(doc, fields), ensure_ascii=False) for doc in docs
            ), True

    def _handle_import(self, store, body, schema=None, action="create"):
        lines = [line for line in (body or "").split("\n") if line.strip()]
        results = []
        for line in lines:
            try:
                doc = json.loads(line)
            except ValueError as exc:
                results.append(json.dumps({"success": False, "error": str(exc)}))
                continue
            doc_id = str(doc.get("id", len(store)))
            if doc_id in self.unanswered:
                continue
            if (action, doc_id) in self.rejected:
                results.append(json.dumps({"code": 400, "error": "Rejected.", "success": False}))
                continue
            if action == "update":
                if doc_id not in store:
                    error = f"Could not find a document with id: {doc_id}"
                    results.append(json.dumps({"code": 404, "error": error, "success": False}))
                    continue
                doc = {**store[doc_id], **doc}
            doc = {name: value for name, value in doc.items() if value is not None}
            problem = validate_document(schema or {}, doc)
            if problem:
                results.append(json.dumps({"success": False, "error": problem}))
                continue
            doc["id"] = doc_id
            store[doc_id] = doc
            results.append(json.dumps({"success": True}))
        return 200, "\n".join(results), True

    def _handle_update(self, store, body, params):
        filter_by = (params.get("filter_by") or [""])[0]
        doc = json.loads(body) if body else {}
        matched = self._filter_ids(store, filter_by)
        for doc_id in matched:
            store[doc_id].update(doc)
        return 200, {"num_updated": len(matched)}, False

    def _handle_delete(self, store, params):
        filter_by = (params.get("filter_by") or [""])[0]
        matched = self._filter_ids(store, filter_by)
        for doc_id in matched:
            store.pop(doc_id, None)
        return 200, {"num_deleted": len(matched)}, False

    def _filter_ids(self, store, filter_by):
        """Understand the small subset of filter_by syntax used for ids."""
        if not filter_by:
            return []
        expr = filter_by.strip()
        if not expr.startswith("id:"):
            return []
        values = expr[len("id:") :].strip()
        values = values.lstrip("=").strip()
        if values.startswith("[") and values.endswith("]"):
            values = values[1:-1]
        wanted = {v.strip().strip("`'\"") for v in values.split(",") if v.strip()}
        return [doc_id for doc_id in list(store) if doc_id in wanted]

    def _handle_search(self, store, params):
        query = (params.get("q") or ["*"])[0]
        query_by = (params.get("query_by") or [""])[0].split(",")
        filter_by = (params.get("filter_by") or [""])[0]
        sort_by = (params.get("sort_by") or [""])[0]
        limit = int((params.get("limit") or params.get("per_page") or ["10"])[0])
        page = int((params.get("page") or ["1"])[0])
        offset = int((params.get("offset") or [(page - 1) * limit])[0])
        prefix = (params.get("prefix") or ["true"])[0].lower() == "true"

        docs = list(store.values())

        if filter_by.strip():
            try:
                docs = [d for d in docs if evaluate_filter(filter_by, d)]
            except FilterSyntaxError as exc:
                return 400, {"message": str(exc)}, False

        if query not in ("*", ""):
            docs = [doc for doc in docs if _matches_query(query, query_by, prefix, doc)]

        docs = self._sort(docs, sort_by)

        found = len(docs)
        fields = _included_fields(params)
        window = [_only(doc, fields) for doc in docs[offset : offset + limit]]
        return (
            200,
            {
                "found": found,
                "out_of": len(store),
                "page": page,
                "hits": [{"document": doc, "highlights": []} for doc in window],
                "facet_counts": self._count_facets(docs, params),
            },
            False,
        )

    @staticmethod
    def _count_facets(docs, params):
        facets = []
        for name in filter(None, (params.get("facet_by") or [""])[0].split(",")):
            counts = Counter()
            for doc in docs:
                value = doc.get(name, [])
                counts.update(value if isinstance(value, list) else [value])
            entries = [{"value": str(v), "count": count} for v, count in counts.most_common()]
            facets.append({"field_name": name, "counts": entries})
        return facets

    @staticmethod
    def _sort(docs, sort_by):
        """Apply the leading sortable clause of a Typesense sort_by string."""
        for clause in (c.strip() for c in sort_by.split(",") if c.strip()):
            field, _, direction = clause.partition(":")
            if field.startswith(("_", " ")) or "_eval" in clause:
                # _text_match and friends: the fake does not score.
                continue
            reverse = direction.strip().lower() == "desc"
            return sorted(
                docs,
                key=lambda d: _sort_key(d.get(field)),
                reverse=reverse,
            )
        return docs


def _included_fields(params):
    return [name for name in (params.get("include_fields") or [""])[0].split(",") if name]


def _only(doc, fields):
    return {name: doc[name] for name in fields if name in doc} if fields else doc


def _tokens(value):
    """Split a text into words without case and accents, as Typesense does."""
    texts = value if isinstance(value, list) else [value]
    folded = unicodedata.normalize("NFKD", " ".join(str(text) for text in texts)).lower()
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return re.findall(r"\w+", folded)


def _matches_query(query, query_by, prefix, doc):
    """All words of ``q`` have to be in the text, the last one can be the start of a word."""
    words = [word for field in query_by for word in _tokens(doc.get(field.strip(), ""))]
    text = f" {' '.join(words)} "
    terms = re.findall(r'(-?)("[^"]*"|\S+)', query)
    for position, (excluded, term) in enumerate(terms):
        needle = " ".join(_tokens(term))
        starts = prefix and position == len(terms) - 1 and not term.startswith('"')
        found = f" {needle}" in text if starts else f" {needle} " in text
        if found == bool(excluded):
            return False
    return True


def _matches_words(condition, value):
    """``field:word``, ``field:start*`` and ``field:!word`` look at single words."""
    condition = condition.strip("`")
    excluded = condition.startswith("!")
    word = condition.lstrip("!")
    needle = (_tokens(word) or [""])[0]
    words = _tokens(value) if value else []
    if word.endswith("*"):
        found = any(candidate.startswith(needle) for candidate in words)
    else:
        found = needle in words
    return found != excluded


class FilterSyntaxError(ValueError):
    """The fake could not parse a filter_by expression."""


# ---------------------------------------------------------------------------
# Schema and document validation
#
# Typesense rejects a collection or a document that does not match its own
# rules, and does it with a 400 that is easy to miss in a log.  The fake
# enforces the rules that plone.typesense can plausibly get wrong, so those
# rejections show up as test failures instead.
# ---------------------------------------------------------------------------

NUMERIC_TYPES = {"int32", "int64", "float"}

#: name -> predicate a value of that declared type has to satisfy
TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "string[]": lambda v: isinstance(v, list)
    and all(isinstance(i, str) for i in v),
    "int32": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "int64": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    "int32[]": lambda v: isinstance(v, list),
    "int64[]": lambda v: isinstance(v, list),
    "bool[]": lambda v: isinstance(v, list),
    "float[]": lambda v: isinstance(v, list),
    "auto": lambda v: True,
    "auto[]": lambda v: True,
    "object": lambda v: isinstance(v, dict),
    "object[]": lambda v: isinstance(v, list),
}


def validate_schema(schema):
    """Return a rejection message for an invalid collection schema, or None."""
    if not schema.get("name"):
        return "Parameter `name` is required"
    fields = schema.get("fields")
    if not isinstance(fields, list) or not fields:
        return "Parameter `fields` is required and must be a non-empty array"

    by_name = {}
    for field in fields:
        if not isinstance(field, dict) or not field.get("name"):
            return "Each field must have a `name`"
        if "type" not in field:
            return f"Field `{field['name']}` must have a `type`"
        if field["type"] not in TYPE_CHECKS:
            return f"Field `{field['name']}` has an unknown type `{field['type']}`"
        by_name[field["name"]] = field

    sorting_field = schema.get("default_sorting_field")
    if sorting_field:
        declared = by_name.get(sorting_field)
        if declared is None:
            return (
                f"Default sorting field `{sorting_field}` is not part of the "
                "schema"
            )
        if declared["type"] not in NUMERIC_TYPES:
            return (
                f"Default sorting field `{sorting_field}` must be of type "
                "int32, int64 or float"
            )
        if declared.get("optional"):
            return (
                f"Default sorting field `{sorting_field}` cannot be optional"
            )
    return None


def _has_auto_field(schema):
    return any(f.get("name") == ".*" for f in schema.get("fields", []))


def validate_document(schema, doc):
    """Return a rejection message for a document the schema forbids, or None."""
    fields = {
        f["name"]: f
        for f in schema.get("fields", [])
        if isinstance(f, dict) and f.get("name") and f["name"] != ".*"
    }
    nested_enabled = bool(schema.get("enable_nested_fields"))

    for name, field in fields.items():
        if name not in doc:
            if field.get("optional"):
                continue
            return f"Field `{name}` has been declared in the schema, but is not found in the document."
        value = doc[name]
        if value is None:
            if field.get("optional"):
                continue
            return f"Field `{name}` must be a {field['type']}."
        check = TYPE_CHECKS[field["type"]]
        if not check(value):
            return (
                f"Field `{name}` must be a {field['type']}, "
                f"got {type(value).__name__}: {value!r}"
            )

    if not nested_enabled:
        for name, value in doc.items():
            if isinstance(value, dict):
                return (
                    f"Field `{name}` is an object, but `enable_nested_fields` "
                    "is not enabled for this collection."
                )
            if isinstance(value, list) and any(
                isinstance(item, dict) for item in value
            ):
                return (
                    f"Field `{name}` contains objects, but "
                    "`enable_nested_fields` is not enabled for this collection."
                )

    if not _has_auto_field(schema):
        unknown = set(doc) - set(fields) - {"id"}
        if unknown:
            return (
                "Field(s) "
                + ", ".join(f"`{n}`" for n in sorted(unknown))
                + " not found in the schema."
            )
    return None


def _sort_key(value):
    """Order mixed types the way a typed Typesense field would."""
    if value is None:
        return (2, "")
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, (int, float)):
        return (0, value)
    return (1, str(value))


def _coerce(text):
    """Turn a filter literal into the Python value it compares against."""
    text = text.strip()
    if text.startswith("`") and text.endswith("`") and len(text) > 1:
        return text[1:-1]
    if text in ("true", "false"):
        return text == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text.strip("'\"")


def _split_top_level(expr, operator):
    """Split on `operator` outside parentheses, brackets and backticks."""
    parts = []
    depth = 0
    in_quote = False
    current = []
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == "`":
            in_quote = not in_quote
        elif not in_quote and ch in "([":
            depth += 1
        elif not in_quote and ch in ")]":
            depth -= 1
        elif (
            not in_quote
            and depth == 0
            and expr.startswith(operator, i)
        ):
            parts.append("".join(current))
            current = []
            i += len(operator)
            continue
        current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _contains(doc_value, wanted):
    """Typesense matches an array field if any element matches."""
    if isinstance(doc_value, (list, tuple, set)):
        return any(_scalar_equal(v, wanted) for v in doc_value)
    return _scalar_equal(doc_value, wanted)


def _scalar_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return bool(left) == bool(right)
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return str(left) == str(right)


def _compare(doc_value, operator, wanted):
    if isinstance(doc_value, (list, tuple, set)):
        return any(_compare(v, operator, wanted) for v in doc_value)
    try:
        if operator == ">":
            return doc_value > wanted
        if operator == ">=":
            return doc_value >= wanted
        if operator == "<":
            return doc_value < wanted
        if operator == "<=":
            return doc_value <= wanted
    except TypeError:
        return False
    raise FilterSyntaxError(f"unknown operator {operator!r}")


def _evaluate_condition(expr, doc):
    field, sep, rest = expr.partition(":")
    if not sep:
        raise FilterSyntaxError(f"not a condition: {expr!r}")
    field = field.strip()
    rest = rest.strip()
    value = doc.get(field)

    for operator in (">=", "<=", "!=", "="):
        if rest.startswith(operator):
            literal = rest[len(operator) :].strip()
            if operator == "!=":
                if literal.startswith("[") and literal.endswith("]"):
                    wanted = [_coerce(v) for v in literal[1:-1].split(",") if v.strip()]
                    return not any(_contains(value, w) for w in wanted)
                return not _contains(value, _coerce(literal))
            if operator == "=":
                if literal.startswith("[") and literal.endswith("]"):
                    wanted = [_coerce(v) for v in literal[1:-1].split(",") if v.strip()]
                    return any(_contains(value, w) for w in wanted)
                return _contains(value, _coerce(literal))
            return _compare(value, operator, _coerce(literal))

    for operator in (">", "<"):
        if rest.startswith(operator):
            return _compare(value, operator, _coerce(rest[1:]))

    if rest.startswith("[") and rest.endswith("]"):
        inner = rest[1:-1]
        if ".." in inner:
            low, _, high = inner.partition("..")
            return _compare(value, ">=", _coerce(low)) and _compare(
                value, "<=", _coerce(high)
            )
        wanted = [_coerce(v) for v in inner.split(",") if v.strip()]
        return any(_contains(value, w) for w in wanted)

    if value is None or isinstance(value, str):
        return _matches_words(rest, value)
    return _contains(value, _coerce(rest))


def evaluate_filter(expr, doc):
    """Evaluate a Typesense ``filter_by`` expression against one document."""
    expr = expr.strip()
    if not expr:
        return True

    ors = _split_top_level(expr, "||")
    if len(ors) > 1:
        return any(evaluate_filter(part, doc) for part in ors)

    ands = _split_top_level(expr, "&&")
    if len(ands) > 1:
        return all(evaluate_filter(part, doc) for part in ands)

    if expr.startswith("(") and expr.endswith(")"):
        return evaluate_filter(expr[1:-1], doc)

    return _evaluate_condition(expr, doc)
