#!/bin/bash
# Disposable development and test server. Keep this terminal open.
set -euo pipefail
umask 077

if command -v docker >/dev/null; then
    runtime=docker
elif command -v podman >/dev/null; then
    runtime=podman
else
    echo 'Install Docker or Podman.' >&2
    exit 1
fi

work=$(mktemp -d)
container=''
cleanup() {
    if [[ -n $container ]]; then
        "$runtime" rm -f "$container" >/dev/null || true
    fi
    rm -f "$work/.env" "$work/typesense.json"
    rmdir "$work"
}
trap cleanup EXIT
key=$(openssl rand -hex 32)
printf 'TYPESENSE_API_KEY=%s\n' "$key" > "$work/.env"
container=$("$runtime" run --rm -d -p 127.0.0.1::8108 --tmpfs /data \
    --env-file "$work/.env" docker.io/typesense/typesense:30.2 --data-dir=/data)
address=$("$runtime" port "$container" 8108/tcp)
[[ $address =~ ^127\.0\.0\.1:([0-9]+)$ ]]
printf 'TYPESENSE_PORT=%s\n' "${BASH_REMATCH[1]}" >> "$work/.env"
curl -fsS --retry 20 --retry-connrefused --retry-delay 1 "http://$address/health" >/dev/null
printf 'Disposable Typesense at %s. Private directory: %s\n' "$address" "$work"
if (( $# )); then
    export TYPESENSE_API_KEY="$key" TYPESENSE_PORT="${address##*:}" TYPESENSE_TEST_SERVER=1
    "$@"
else
    echo 'Press Ctrl-C to remove this container, its data and the temporary credentials.'
    "$runtime" wait "$container" >/dev/null
fi
