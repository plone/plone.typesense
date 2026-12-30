#!/bin/bash
set -euo pipefail
umask 022

if (( EUID != 0 )); then
    echo "Run this installer as root." >&2
    exit 1
fi

source_dir=$(dirname "$(realpath "$0")")
target=${1:-/opt/docker/typesense}
target=${target%/}
if (( $# > 1 )) || [[ ! $target =~ ^/[a-zA-Z0-9_./-]+$ || $target != "$(realpath -m "$target")" ]]; then
    echo "Usage: $0 [/absolute/path/to/typesense]" >&2
    exit 1
fi

for tool in docker systemctl openssl curl jq; do
    command -v "$tool" >/dev/null || { echo "Missing command: $tool" >&2; exit 1; }
done
docker compose version

# A writable parent would let another user replace the script systemd runs as root.
parent=$(dirname "$target")
while [[ $parent != / ]]; do
    if [[ -d $parent ]]; then
        mode=0$(stat -c %a "$parent")
        if [[ $(stat -c %u "$parent") != 0 ]] || (( mode & 0022 )); then
            echo "$parent must be owned by root and not writable by group or others." >&2
            exit 1
        fi
    fi
    parent=$(dirname "$parent")
done

if [[ ! -d $target ]]; then
    install -d -m 0700 "$target"
elif [[ $(stat -c '%u:%a' "$target") != 0:700 ]]; then
    echo "$target must be a dedicated root-owned directory with mode 0700." >&2
    exit 1
fi

cd "$target"
if [[ ! -e .env ]]; then
    key=$(openssl rand -hex 32)
    (umask 077; printf 'TYPESENSE_VERSION=30.2\nTYPESENSE_API_KEY=%s\n' "$key" > .env)
fi
chmod 0600 .env
install -m 0644 "$source_dir/compose.yml" .
install -m 0755 "$source_dir/update.sh" .
docker compose config --quiet

units=/etc/systemd/system
sed "s|^WorkingDirectory=.*|WorkingDirectory=$target|" \
    "$source_dir/typesense-update.service" > "$units/typesense-update.service"
install -m 0644 "$source_dir/typesense-update.timer" "$units/"
systemctl daemon-reload
systemctl enable --now typesense-update.timer
systemctl start typesense-update.service
echo "Typesense installed. The API key is in $target/.env."
