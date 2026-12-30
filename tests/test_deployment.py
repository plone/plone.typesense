"""Exercise the packaged commands without installing a server or touching systemd."""

import fcntl
import json
import os
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock

import pytest

from plone.typesense import deployment
from plone.typesense.deployment import server as server_module
from plone.typesense.deployment.server import ProvisionError, Server


@pytest.fixture
def server(monkeypatch):
    responses = {"/collections": [], "/aliases": {"aliases": []}, "/keys": {"keys": []}}
    issued = responses["/keys"]["keys"]

    def request(method, path, body=None):
        if method == "GET":
            return responses[path]
        if method == "POST" and path == "/keys":
            key = dict(body, id=len(issued), value=f"secret-{len(issued)}", value_prefix="secr")
            issued.append(key)
            return key
        if method == "DELETE":
            assert path == f"/keys/{issued[-1]['id']}"
            return issued.pop()
        raise AssertionError(method)

    monkeypatch.setattr(Server, "request", Mock(side_effect=request))
    return responses


@pytest.fixture
def credentials(tmp_path):
    return tmp_path / "typesense.json"


@pytest.fixture
def run(tmp_path, credentials, server, capsys):
    env = tmp_path / ".env"
    env.touch(mode=0o600)
    env.write_text("TYPESENSE_API_KEY=bootstrap-secret\nTYPESENSE_PORT=34716\n")

    def provision(*options, path="/Plone", slug="plone", status=0):
        result = deployment.main([
            "provision",
            "--deployment",
            "prod",
            "--site-path",
            path,
            "--site-slug",
            slug,
            "--credentials",
            str(credentials),
            "--env-file",
            str(env),
            *options,
        ])
        stdout, stderr = capsys.readouterr()
        assert "secret" not in stdout + stderr
        assert result == status, stdout + stderr
        return stdout + stderr

    return provision


def test_install_server_uses_packaged_assets(monkeypatch):
    execute = Mock()
    monkeypatch.setattr(deployment.os, "execv", execute)
    deployment.main(["install-server", "/srv/typesense"])
    directory = Path(deployment.__file__).parent
    execute.assert_called_once_with(
        "/bin/bash", ["/bin/bash", str(directory / "install.sh"), "/srv/typesense"]
    )
    for name in (
        "install.sh",
        "compose.yml",
        "update.sh",
        "typesense-update.timer",
        "typesense-update.service",
    ):
        assert (directory / name).is_file()


def test_reject_redirect_without_disclosing_response_or_contacting_proxy(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(server_module, "HTTPConnection", connect)
    response = connect.return_value.getresponse.return_value
    response.status = 307
    response.read.return_value = b"secret"
    with pytest.raises(ProvisionError, match="HTTP 307") as error:
        Server("TYPESENSE_API_KEY=secret").check_namespace("prod-plone-content", existing=False)
    assert "secret" not in str(error.value)
    connect.assert_called_once_with("127.0.0.1", 8108, timeout=10)
    response.read.assert_not_called()


def test_repeat_and_second_site_preserve_credentials(run, server, credentials):
    assert "PLONE_TYPESENSE_CREDENTIALS" in run()
    assert credentials.stat().st_mode & 0o777 == 0o600
    first = json.loads(credentials.read_text())
    assert first["endpoint"] == "http://127.0.0.1:34716"
    site = first["sites"]["/Plone"]
    assert site["alias"] == "prod-plone-content"
    assert site["key_ids"] == {"index_key": 0, "alias_key": 1}
    assert "search_key" not in site
    first["additional_nodes"] = ["https://failover.example.org"]
    credentials.write_text(json.dumps(first))
    assert "unchanged" in run()
    assert credentials.read_text() == json.dumps(first)
    run("--browser-search", path="/Folder/News", slug="news")
    updated = json.loads(credentials.read_text())
    news = updated["sites"].pop("/Folder/News")
    assert updated == first
    assert news["alias"] == "prod-news-content"
    assert news["search_key"] == "secret-4"
    index, alias, search = server["/keys"]["keys"][2:]
    assert index["collections"] == search["collections"] == ["^prod-news-content-[1-9][0-9]*$"]
    assert search["actions"] == ["documents:search"]
    assert alias["actions"] == ["aliases:get", "aliases:upsert", "aliases:delete"]
    assert alias["collections"] == ["prod-news-content"]


def test_rotation_requires_opt_in_and_does_not_revoke_old_keys(run, server, credentials):
    run("--rotate", status=1)
    run("--browser-search")
    original = credentials.read_bytes()
    run("--no-browser-search", status=1)
    run(slug="different", status=1)
    run(path="/Another", status=1)
    assert original == credentials.read_bytes()
    notice = run("--rotate")
    assert "Previous key IDs: 0 1 2" in notice
    assert "DELETE /keys/<id>" in notice
    assert "search_key" in json.loads(credentials.read_text())["sites"]["/Plone"]
    run("--rotate", "--no-browser-search")
    assert "search_key" not in json.loads(credentials.read_text())["sites"]["/Plone"]
    assert len(server["/keys"]["keys"]) == 8


@pytest.mark.parametrize(
    "contents",
    [
        "not json secret",
        '{"sites": {}, "endpoint": "http://127.0.0.1:34716"}',
        '{"endpoint":"http://127.0.0.1:34716","sites":{"/Bad":{"index_key":"secret"}}}',
    ],
)
def test_invalid_file_is_not_rewritten_or_sent(run, credentials, contents):
    credentials.touch(mode=0o600)
    credentials.write_text(contents)
    run(status=1)
    assert credentials.read_text() == contents
    Server.request.assert_not_called()


def test_reject_unsafe_files_and_destinations(run, credentials, tmp_path):
    run(path="/../Plone", status=1)
    run(slug="site.*", status=1)
    env = tmp_path / ".env"
    env.chmod(0o644)
    run(status=1)
    env.chmod(0o600)
    credentials.symlink_to(tmp_path / "missing")
    run(status=1)
    Server.request.assert_not_called()
    credentials.unlink()
    run()
    original = credentials.read_bytes()
    credentials.chmod(0o644)
    run("--rotate", status=1)
    credentials.chmod(0o600)
    env.write_text("TYPESENSE_API_KEY=bootstrap-secret\nTYPESENSE_PORT=32109\n")
    run("--rotate", status=1)
    assert credentials.read_bytes() == original


@pytest.mark.parametrize("port", ["0", "65536", "bad", "8108@remote", "10\nTYPESENSE_PORT=2"])
def test_only_numeric_loopback_ports(port):
    with pytest.raises(ProvisionError):
        Server(f"TYPESENSE_API_KEY=example\nTYPESENSE_PORT={port}")


@pytest.mark.parametrize(
    "resource, data",
    [
        ("/collections", [{"name": "prod-plone-content-2"}]),
        ("/collections", [{"name": "prod-plone-content"}]),
        ("/aliases", {"aliases": [{"name": "prod-plone-content", "collection_name": "other"}]}),
        ("/aliases", {"aliases": [{"name": "other", "collection_name": "prod-plone-content-1"}]}),
        ("/aliases", {"aliases": [{"name": "prod-plone-content-1", "collection_name": "other"}]}),
        ("/keys", {"keys": [{"collections": ["^prod-plone-content-[1-9][0-9]*$"]}]}),
    ],
)
def test_namespace_already_reserved(run, credentials, server, resource, data):
    server[resource] = data
    run(status=1)
    assert not credentials.exists()
    assert all(call.args[0] == "GET" for call in Server.request.call_args_list)


def test_rotation_refuses_a_reassigned_namespace(run, credentials, server):
    run()
    stale = credentials.read_bytes()
    credentials.unlink()
    server["/keys"]["keys"].clear()
    run(path="/Replacement")
    credentials.write_bytes(stale)
    run("--rotate", status=1)
    assert credentials.read_bytes() == stale
    assert len(server["/keys"]["keys"]) == 2


@pytest.mark.parametrize("field", ["actions", "collections", "value_prefix"])
def test_repeat_and_rotation_require_matching_live_grants(run, credentials, server, field):
    run()
    original = credentials.read_bytes()
    server["/keys"]["keys"][0][field] = ["*"]
    run(status=1)
    run("--rotate", status=1)
    assert credentials.read_bytes() == original
    assert len(server["/keys"]["keys"]) == 2


def test_provisioning_lock_survives_replacement_of_dotenv(run, tmp_path):
    request = Server.request.side_effect

    def replace_env(*args):
        env = tmp_path / ".env"
        replacement = tmp_path / "updated"
        replacement.touch(mode=0o600)
        replacement.write_text(env.read_text())
        replacement.replace(env)
        directory = os.open(tmp_path, os.O_DIRECTORY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(directory)
        Server.request.side_effect = request
        return request(*args)

    Server.request.side_effect = replace_env
    run()


def test_rotation_refuses_a_foreign_alias_target(run, credentials, server):
    run()
    original = credentials.read_bytes()
    server["/aliases"]["aliases"].append({
        "name": "prod-plone-content",
        "collection_name": "prod-news-content-1",
    })
    run("--rotate", status=1)
    assert credentials.read_bytes() == original
    assert len(server["/keys"]["keys"]) == 2


def test_failed_write_rolls_back_only_new_keys(run, credentials, server, monkeypatch):
    run()
    original = credentials.read_bytes()
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("secret")))
    run("--rotate", status=1)
    assert credentials.read_bytes() == original
    assert len(server["/keys"]["keys"]) == 2
    assert sorted(p.name for p in credentials.parent.iterdir()) == [".env", "typesense.json"]


def test_failed_key_creation_and_failed_cleanup_report_only_id(run, credentials):
    Server.request.side_effect = [
        [],
        {"aliases": []},
        {"keys": []},
        {"value": "secret", "id": 0},
        ProvisionError("Creation failed"),
        ProvisionError("Deletion failed"),
    ]
    assert "revoke unused key ID 0" in run(status=1)
    assert not credentials.exists()


def test_drop_in_requires_root(run, monkeypatch):
    monkeypatch.setattr(deployment.os, "geteuid", lambda: 1000)
    assert "root" in run("--plone-unit", "plone.service", status=1)
    Server.request.assert_not_called()


def test_drop_in_only_contains_a_path_and_preserves_existing_files(
    tmp_path, credentials, monkeypatch
):
    monkeypatch.setattr(deployment, "SYSTEMD", tmp_path)
    path = tmp_path / "plone@2.service.d" / "typesense.conf"
    with ExitStack() as cleanup:
        for invalid in ("typesense-update.service", "../plone.service", "service\n[Unit]"):
            with pytest.raises(ProvisionError):
                deployment._drop_in(invalid, credentials, cleanup)
        deployment._drop_in("plone@2.service", credentials, cleanup)
        assert path.read_text() == f"[Service]\nLoadCredential=typesense.json:{credentials}\n"
        with ExitStack() as repeat:
            deployment._drop_in("plone@2.service", credentials, repeat)
            with pytest.raises(ProvisionError):
                deployment._drop_in("plone@2.service", tmp_path / "other.json", repeat)
        assert path.exists()
        path.chmod(0o666)
        with pytest.raises(ProvisionError, match="Untrusted"):
            deployment._drop_in("plone@2.service", credentials, cleanup)
    assert not path.exists()
