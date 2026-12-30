# ruff: noqa: S603
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from plone.typesense import deployment

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="Typesense updates require jq")


def release(tag, *, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


@pytest.fixture
def update(tmp_path, monkeypatch):
    script = shutil.copy(Path(deployment.__file__).with_name("update.sh"), tmp_path)
    env = tmp_path / ".env"
    env.write_text("TYPESENSE_VERSION=30.2\nTYPESENSE_API_KEY=example\n")
    env.chmod(0o600)
    curl = tmp_path / "curl"
    curl.write_text("""#!/bin/bash
case "${!#}" in
    https://api.github.com/repos/typesense/typesense/releases*)
        echo "$RELEASES"; exit "$LOOKUP_STATUS" ;;
    http://127.0.0.1:18178/health)
        if [[ ! -e probed ]]; then touch probed; exit 56; fi
        echo "$HEALTH" ;;
    *) exit 1 ;;
esac
""")
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/bash
echo "$*" >> calls
case "$*" in
    'compose pull typesense') echo "$TYPESENSE_VERSION" > pulled; exit "$PULL_STATUS" ;;
    'compose up '*) [[ $TYPESENSE_VERSION == "$(<pulled)" ]] ;;
    'compose port typesense 8108') echo 127.0.0.1:18178 ;;
    *) exit 1 ;;
esac
""")
    (tmp_path / "sleep").symlink_to("/bin/true")
    curl.chmod(0o755)
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    def run(*releases, lookup=0, pull=0, healthy=True):
        monkeypatch.setenv("RELEASES", json.dumps(releases))
        monkeypatch.setenv("LOOKUP_STATUS", str(lookup))
        monkeypatch.setenv("PULL_STATUS", str(pull))
        monkeypatch.setenv("HEALTH", json.dumps({"ok": healthy}))
        return subprocess.run(["/bin/bash", script], cwd=tmp_path, check=False).returncode

    return run


def test_updates_to_highest_stable_release_in_same_major(update, tmp_path):
    status = update(
        release("v31.0"),
        release("v30.13", draft=True),
        release("v30.12", prerelease=True),
        release("v30.11.rc1"),
        release("v30.10.1"),
        release("v30.9"),
    )
    assert status == 0
    assert (tmp_path / "pulled").read_text().strip() == "30.10.1"
    env = tmp_path / ".env"
    assert env.read_text() == "TYPESENSE_VERSION=30.10.1\nTYPESENSE_API_KEY=example\n"
    assert env.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "calls").read_text().splitlines() == [
        "compose pull typesense",
        "compose up -d --pull never typesense",
        "compose port typesense 8108",
    ]


def test_never_downgrades(update, tmp_path):
    assert update(release("v31.0"), release("v30.1")) == 0
    assert (tmp_path / "pulled").read_text().strip() == "30.2"


@pytest.mark.parametrize("failure", [{"lookup": 22}, {"pull": 1}])
def test_failed_lookup_or_pull_leaves_running_version_alone(update, tmp_path, failure):
    env = tmp_path / ".env"
    original = env.read_text()
    assert update(release("v30.3"), **failure) != 0
    assert env.read_text() == original
    calls = tmp_path / "calls"
    assert not calls.exists() or calls.read_text() == "compose pull typesense\n"


def test_unhealthy_server_fails_the_unit_and_keeps_the_last_good_version(update, tmp_path):
    env = tmp_path / ".env"
    original = env.read_text()
    assert update(release("v30.3"), healthy=False) != 0
    assert env.read_text() == original
