"""Opt in with PLONE_TYPESENSE_TEST_DOCKER=1. Never use an existing server."""

# ruff: noqa: S603, S607
import json
import os
import secrets
import subprocess
import time

import httpx
import pytest

from plone.typesense.deployment import main
from plone.typesense.deployment.server import ProvisionError, Server

pytestmark = pytest.mark.skipif(
    os.getenv("PLONE_TYPESENSE_TEST_DOCKER") != "1", reason="requires Docker and Typesense 30.2"
)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


@pytest.fixture
def server(tmp_path):
    env = tmp_path / ".env"
    env.touch(mode=0o600)
    env.write_text(f"TYPESENSE_API_KEY={secrets.token_hex(32)}\n")
    container = docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::8108",
        "--env-file",
        str(env),
        "--tmpfs",
        "/data",
        "typesense/typesense:30.2",
        "--data-dir=/data",
    )
    try:
        address = docker("port", container, "8108/tcp")
        assert address.startswith("127.0.0.1:")
        env.write_text(f"{env.read_text()}TYPESENSE_PORT={address.split(':')[1]}\n")
        server = Server(env.read_text())
        for _ in range(60):
            try:
                if server.request("GET", "/health")["ok"]:
                    break
            except ProvisionError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail("Disposable Typesense failed to start")
        yield server
    finally:
        docker("rm", "-f", container)


def test_issued_keys_against_typesense_30_2(server, tmp_path):
    alias = "prod-plone-content"
    name = alias + "-12"
    foreign = "prod-news-content-1"
    fields = [{"name": "title", "type": "string"}]
    credentials = tmp_path / "typesense.json"
    command = [
        "provision",
        "--deployment",
        "prod",
        "--site-path",
        "/Plone",
        "--site-slug",
        "plone",
        "--env-file",
        str(tmp_path / ".env"),
        "--credentials",
        str(credentials),
        "--browser-search",
    ]
    assert main(command) == 0
    site = json.loads(credentials.read_text())["sites"]["/Plone"]
    with httpx.Client(base_url=server.endpoint, trust_env=False) as client:
        with pytest.raises(ProvisionError, match="keys"):
            server.check_namespace(alias, existing=False)

        def request(field, method, path, **kwargs):
            response = client.request(
                method, path, headers={"X-TYPESENSE-API-KEY": site[field]}, **kwargs
            )
            return response.status_code

        schema = {"name": name, "fields": fields}
        assert request("index_key", "POST", "/collections", json=schema) == 201
        assert request("index_key", "GET", f"/collections/{name}") == 200
        foreign_schema = {"name": foreign, "fields": fields}
        assert request("index_key", "POST", "/collections", json=foreign_schema) == 401
        assert request("alias_key", "GET", f"/collections/{name}") == 401
        assert request("index_key", "GET", f"/aliases/{alias}") == 401
        target = {"collection_name": name}
        assert request("alias_key", "PUT", f"/aliases/{alias}", json=target) == 200
        assert request("alias_key", "GET", f"/aliases/{alias}") == 200
        assert main(command) == 0
        docs = f"/collections/{name}/documents"
        doc = '{"id":"1","title":"A"}'
        assert request("index_key", "POST", f"{docs}/import?action=upsert", content=doc) == 200
        assert request("index_key", "GET", f"{docs}/1") == 200
        assert request("index_key", "GET", f"{docs}/export") == 200
        assert request("search_key", "GET", f"{docs}/export") == 401
        multi = {"searches": [{"collection": name, "q": "*", "query_by": "title"}]}
        assert request("index_key", "POST", "/multi_search", json=multi) == 200
        server.request("POST", "/collections", foreign_schema)
        assert request("index_key", "DELETE", f"/collections/{foreign}") == 401
        for field in ("search_key", "alias_key", "index_key"):
            assert request(field, "GET", "/keys") == 401
        for field in ("search_key", "index_key"):
            search = "documents/search?q=*&query_by=title"
            assert request(field, "GET", f"/collections/{name}/{search}") == 200
            assert request(field, "GET", f"/collections/{alias}/{search}") == 401
            assert request(field, "GET", f"/collections/{foreign}/{search}") == 401
        assert main([*command, "--rotate"]) == 0
        assert len(server.request("GET", "/keys")["keys"]) == 6
        assert request("index_key", "DELETE", f"{docs}?filter_by=id:1") == 200
        assert request("alias_key", "DELETE", f"/aliases/{alias}") == 200
        assert request("index_key", "DELETE", f"/collections/{name}") == 200
    for old_id in site["key_ids"].values():
        server.revoke(old_id)
    assert len(server.request("GET", "/keys")["keys"]) == 3
