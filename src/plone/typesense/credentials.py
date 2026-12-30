"""Read operator-owned Typesense credentials, never Plone registry records."""

import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

SITE_PATH = re.compile(r"(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+")


def numbered(alias):
    return f"^{alias}-[1-9][0-9]*$"


class InvalidCredentials(ValueError):
    def __init__(self):
        super().__init__("Missing or invalid Typesense credentials")


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InvalidCredentials
    return obj


def node(endpoint):
    if not isinstance(endpoint, str) or not re.fullmatch(
        r"https?://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]+)?", endpoint
    ):
        raise InvalidCredentials
    url = urlsplit(endpoint)
    if url.port == 0:
        raise InvalidCredentials
    return {
        "protocol": url.scheme,
        "host": url.hostname,
        "port": url.port or (443 if url.scheme == "https" else 80),
    }


def _validate_sites(sites):
    if not isinstance(sites, dict) or not sites:
        raise InvalidCredentials
    aliases, keys = set(), set()
    for path, site in sites.items():
        if not SITE_PATH.fullmatch(path):
            raise InvalidCredentials
        if not isinstance(site, dict) or site.keys() - {
            "alias",
            "index_key",
            "alias_key",
            "search_key",
            "key_ids",
            "grant_id",
        }:
            raise InvalidCredentials
        alias = site.get("alias")
        if not isinstance(alias, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*-content", alias):
            raise InvalidCredentials
        if alias in aliases:
            raise InvalidCredentials
        aliases.add(alias)
        for field in ("index_key", "alias_key", "search_key"):
            if field == "search_key" and field not in site:
                continue
            key = site.get(field)
            if not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key) or key in keys:
                raise InvalidCredentials
            keys.add(key)


def parse_credentials(text):
    try:
        config = json.loads(text, object_pairs_hook=_unique_object)
        if not isinstance(config, dict) or config.keys() - {
            "endpoint",
            "sites",
            "additional_nodes",
        }:
            raise InvalidCredentials
        node(config.get("endpoint"))
        extra = config.get("additional_nodes", [])
        if not isinstance(extra, list):
            raise InvalidCredentials
        for endpoint in extra:
            node(endpoint)
        _validate_sites(config.get("sites"))
    except (ValueError, RecursionError):
        raise InvalidCredentials from None
    return config


def _credential_path():
    if "CREDENTIALS_DIRECTORY" in os.environ:
        return Path(os.environ["CREDENTIALS_DIRECTORY"]) / "typesense.json"
    return Path(os.environ.get("PLONE_TYPESENSE_CREDENTIALS", ""))


def site_credentials(path):
    source = _credential_path()
    if not source.is_absolute():
        return None
    try:
        with source.open(encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                return None
            config = parse_credentials(stream.read())
    except (OSError, ValueError):
        return None
    site = config["sites"].get(path)
    if site is None:
        return None
    nodes = [node(config["endpoint"]), *map(node, config.get("additional_nodes", []))]
    return {**site, "nodes": nodes}
