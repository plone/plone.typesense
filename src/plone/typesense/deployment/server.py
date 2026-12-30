"""Loopback-only Typesense administration for the operator command."""

import json
import re
import secrets
import sys
from http.client import HTTPConnection, HTTPException

from plone.typesense.credentials import numbered


class ProvisionError(Exception):
    """An operator-facing error that may be printed without revealing keys."""


def key_specs(alias, browser_search):
    # Typesense authorizes the name in the request, even if an alias points elsewhere.
    yield (
        "index_key",
        [
            "collections:get",
            "collections:create",
            "collections:delete",
            "documents:import",
            "documents:get",
            "documents:delete",
            "documents:export",
            "documents:search",
        ],
        numbered(alias),
    )
    # 30.2 does not enforce the collection restriction on alias management.
    yield "alias_key", ["aliases:get", "aliases:upsert", "aliases:delete"], alias
    if browser_search:
        yield "search_key", ["documents:search"], numbered(alias)


def _verify_grants(site, keys):
    grant_id = site.get("grant_id")
    if not grant_id:
        raise ProvisionError("No grant identity. Verify ownership and provision a fresh namespace.")
    by_id = {key["id"]: key for key in keys}
    for field, actions, scope in key_specs(site["alias"], "search_key" in site):
        key = by_id.get(site["key_ids"][field])
        if (
            not key
            or key["description"] != _description(site, field)
            or set(key["actions"]) != set(actions)
            or key["collections"] != [scope]
            or key["value_prefix"] != site[field][:4]
        ):
            raise ProvisionError("Stale credentials. Verify ownership before reprovisioning.")


def _description(site, field):
    return f"plone.typesense {site['alias']} {field} {site['grant_id']}"


class Server:
    def __init__(self, env):
        settings = {}
        for line in env.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            name, _, value = line.partition("=")
            if name not in ("TYPESENSE_API_KEY", "TYPESENSE_PORT", "TYPESENSE_VERSION"):
                raise ProvisionError("Expected simple TYPESENSE_API_KEY, PORT or VERSION settings.")
            if name in settings:
                raise ProvisionError("Duplicate setting in the server .env file.")
            settings[name] = value
        self._key = settings.get("TYPESENSE_API_KEY", "")
        port = settings.get("TYPESENSE_PORT", "8108")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self._key):
            raise ProvisionError("Expected an unquoted TYPESENSE_API_KEY in the server .env file.")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
            raise ProvisionError("Invalid TYPESENSE_PORT in the server .env file.")
        self.port = int(port)
        self.endpoint = f"http://127.0.0.1:{port}"

    def request(self, method, path, body=None):
        # Never pass the bootstrap key to a proxy or follow a redirect.
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"X-TYPESENSE-API-KEY": self._key, "Content-Type": "application/json"}
        try:
            connection.request(method, path, json.dumps(body) if body else None, headers)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise ProvisionError(
                    f"Typesense rejected {method} {path} (HTTP {response.status})."
                )
            return json.load(response)
        except (HTTPException, OSError, ValueError) as error:
            message = f"No valid response from Typesense for {method} {path}."
            if method == "POST":
                message += " Check for unused keys on the server before retrying."
            raise ProvisionError(message) from error
        finally:
            connection.close()

    def check_namespace(self, alias, existing):
        physical = re.compile(numbered(alias))
        for collection in self.request("GET", "/collections"):
            name = collection["name"]
            if name == alias or (not existing and physical.fullmatch(name)):
                raise ProvisionError("An existing collection occupies this namespace.")
        for entry in self.request("GET", "/aliases")["aliases"]:
            name, target = entry["name"], entry["collection_name"]
            if existing and name == alias and physical.fullmatch(target):
                continue
            if alias in (name, target) or physical.fullmatch(name) or physical.fullmatch(target):
                raise ProvisionError("An existing alias conflicts with this namespace.")
        keys = self.request("GET", "/keys")["keys"]
        if existing:
            _verify_grants(existing, keys)
        else:
            # A different credentials file can reserve a site before its first rebuild.
            for key in keys:
                for scope in key["collections"]:
                    if scope in (alias, physical.pattern) or physical.fullmatch(scope):
                        raise ProvisionError("Existing API keys reserve this namespace.")

    def create_site(self, alias, browser_search, rollback):
        site = {"alias": alias, "key_ids": {}, "grant_id": secrets.token_hex(16)}
        for field, actions, scope in key_specs(alias, browser_search):
            key = self.request(
                "POST",
                "/keys",
                {
                    "description": _description(site, field),
                    "actions": actions,
                    "collections": [scope],
                },
            )
            key_id = key.get("id") if isinstance(key, dict) else None
            if type(key_id) is not int or key_id < 0:
                raise ProvisionError("Invalid Typesense key ID. Check the server for unused keys.")
            rollback.callback(self.revoke, key_id)
            site["key_ids"][field] = key_id
            site[field] = key["value"]
        return site

    def revoke(self, key_id):
        try:
            self.request("DELETE", f"/keys/{key_id}")
        except ProvisionError:
            print(f"Cleanup failed: revoke unused key ID {key_id} manually.", file=sys.stderr)
