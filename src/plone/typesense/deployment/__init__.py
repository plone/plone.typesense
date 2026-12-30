"""Explicit host administration commands. Never run from Plone startup or setup."""

# ruff: noqa: S606
import argparse
import fcntl
import json
import os
import re
import stat
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile

from plone.typesense.credentials import SITE_PATH, parse_credentials

from .server import ProvisionError, Server

SYSTEMD = Path("/etc/systemd/system")


def _check_path(path):
    if path != path.resolve():
        raise ProvisionError("Use an absolute path without symlinks or '..'.")
    for parent in path.parents:
        if not parent.exists():
            continue
        info = parent.stat()
        if info.st_uid not in (0, os.geteuid()) or (
            info.st_mode & 0o022 and not (info.st_mode & stat.S_ISVTX and parent != path.parent)
        ):
            raise ProvisionError("Use a trusted directory not writable by other users.")


def _check_private(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ProvisionError("Expected a private file owned by the current user with mode 0600.")


def _write(path, text, mode=0o600):
    with ExitStack() as cleanup:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            cleanup.callback(temporary.unlink, missing_ok=True)
            temporary.chmod(mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        cleanup.pop_all()


def _load(path, endpoint):
    if not path.exists():
        return {"endpoint": endpoint, "sites": {}}
    _check_private(path)
    config = parse_credentials(path.read_text(encoding="utf-8"))
    if config["endpoint"] != endpoint:
        raise ProvisionError("The credentials belong to another endpoint.")
    return config


def _drop_in(unit, credentials, rollback):
    if unit == "typesense-update.service" or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.@-]*\.service", unit
    ):
        raise ProvisionError("Specify the actual Plone .service unit name.")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(credentials)):
        raise ProvisionError("Unsafe credential path for a systemd unit.")
    path = SYSTEMD / f"{unit}.d" / "typesense.conf"
    _check_path(path)
    text = f"[Service]\nLoadCredential=typesense.json:{credentials}\n"
    if path == credentials:
        raise ProvisionError("The credential and drop-in must use different paths.")
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ProvisionError("Untrusted existing Plone drop-in.")
        if path.read_text(encoding="utf-8") != text:
            raise ProvisionError("Refusing to overwrite an existing Plone drop-in.")
        return
    path.parent.mkdir(mode=0o755, exist_ok=True)
    _write(path, text, mode=0o644)
    rollback.callback(path.unlink, missing_ok=True)


def _check_site(args, sites, alias):
    previous = sites.get(args.site_path)
    if previous:
        if previous["alias"] != alias:
            raise ProvisionError("This site already has a different alias.")
        enabled = "search_key" in previous
        if args.browser_search is None:
            args.browser_search = enabled
        if enabled != args.browser_search and not args.rotate:
            raise ProvisionError("Changing browser search requires --rotate.")
    elif args.rotate:
        raise ProvisionError("Cannot rotate a site that has not been provisioned.")
    elif any(site["alias"] == alias for site in sites.values()):
        raise ProvisionError("Another site already owns this alias.")
    return previous


def _rotation_notice(previous):
    ids = previous.get("key_ids")
    if isinstance(ids, dict) and ids and all(type(value) is int for value in ids.values()):
        print("Previous key IDs:", *ids.values())
    print("Verify IDs against the new keys before revoking old keys via DELETE /keys/<id>.")


def provision(args):
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", s) for s in (args.deployment, args.site_slug)):
        raise ProvisionError("Deployment and site slug must use lowercase letters, digits or '-'.")
    if not SITE_PATH.fullmatch(args.site_path):
        raise ProvisionError("Specify the physical Plone site path, e.g. /Plone.")
    alias = f"{args.deployment}-{args.site_slug}-content"
    if args.plone_unit is not None and os.geteuid() != 0:
        raise ProvisionError("Run as root to install a Plone unit drop-in.")
    _check_path(args.credentials)
    _check_path(args.env_file)
    with ExitStack() as locks, ExitStack() as rollback:
        # The updater replaces .env, so lock its stable directory instead of the file.
        directory = os.open(args.env_file.parent, os.O_DIRECTORY)
        locks.callback(os.close, directory)
        fcntl.flock(directory, fcntl.LOCK_EX)
        _check_private(args.env_file)
        server = Server(args.env_file.read_text(encoding="utf-8"))
        config = _load(args.credentials, server.endpoint)
        previous = _check_site(args, config["sites"], alias)
        server.check_namespace(alias, existing=previous)
        if args.plone_unit is not None:
            _drop_in(args.plone_unit, args.credentials, rollback)
        if not previous or args.rotate:
            args.credentials.parent.mkdir(mode=0o700, exist_ok=True)
            site = server.create_site(alias, args.browser_search, rollback)
            config["sites"][args.site_path] = site
            text = json.dumps(config, indent=2) + "\n"
            parse_credentials(text)
            _write(args.credentials, text)
        rollback.pop_all()
    print("Credentials unchanged." if previous and not args.rotate else "Credentials written.")
    if args.plone_unit:
        print("Reload systemd before restarting the Plone unit.")
    else:
        print(f"Set PLONE_TYPESENSE_CREDENTIALS={args.credentials} for non-systemd workers.")
    print("Restart all affected workers and verify search, indexing and rebuild.")
    if args.rotate:
        _rotation_notice(previous)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="plone-typesense")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser(
        "install-server", help="install and start Typesense and its timer"
    )
    install.add_argument(
        "directory",
        nargs="?",
        default="/opt/docker/typesense",
        help="dedicated server directory (default: %(default)s)",
    )
    site = commands.add_parser(
        "provision",
        allow_abbrev=False,
        help="issue or rotate a site's application keys",
        description="Use absolute paths under trusted directories and mode 0600 for private files.",
    )
    site.add_argument("--deployment", required=True)
    site.add_argument("--site-path", required=True, help="physical path, e.g. /Plone")
    site.add_argument("--site-slug", required=True)
    site.add_argument(
        "--env-file",
        type=Path,
        default="/opt/docker/typesense/.env",
        help="server .env: TYPESENSE_API_KEY and optional TYPESENSE_PORT (default: %(default)s)",
    )
    site.add_argument(
        "--credentials",
        type=Path,
        default="/etc/plone/typesense.json",
        help="Plone credential file to create or update (default: %(default)s)",
    )
    site.add_argument("--plone-unit", help="write a LoadCredential drop-in only (root required)")
    site.add_argument(
        "--browser-search",
        action=argparse.BooleanOptionalAction,
        help="issue a search-only parent key (default: off for new sites)",
    )
    site.add_argument("--rotate", action="store_true", help="replace site keys without revoking")
    args = parser.parse_args(argv)
    try:
        if args.command == "install-server":
            script = Path(__file__).with_name("install.sh")
            os.execv("/bin/bash", ["/bin/bash", str(script), args.directory])
        else:
            provision(args)
    except ProvisionError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        print("Check file access, credential format and server responses.", file=sys.stderr)
        return 1
    return 0
