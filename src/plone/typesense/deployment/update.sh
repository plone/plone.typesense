#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

current=$(sed -n 's/^TYPESENSE_VERSION=//p' .env)
if [[ ! $current =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
    echo "Expected a numeric TYPESENSE_VERSION in .env." >&2
    exit 1
fi

# Typesense publishes numbered Docker tags, not a rolling stable tag.
releases='https://api.github.com/repos/typesense/typesense/releases?per_page=100'
version=$(curl -fsS --max-time 30 "$releases" | jq -er --arg current "$current" '
    [.[] | select(.draft == false and .prerelease == false)
         | .tag_name | select(test("^v[0-9]+\\.[0-9]+(\\.[0-9]+)?$")) | ltrimstr("v")]
    + [$current]
    | map(select(split(".")[0] == ($current | split(".")[0])))
    | max_by(split(".") | map(tonumber))
')

export TYPESENSE_VERSION="$version"
docker compose pull typesense
docker compose up -d --pull never typesense
address=$(docker compose port typesense 8108)
for _ in {1..30}; do
    if curl -fs --max-time 5 "http://$address/health" | jq -e '.ok == true' >/dev/null; then
        if [[ $version != "$current" ]]; then
            sed -i "s/^TYPESENSE_VERSION=.*/TYPESENSE_VERSION=$version/" .env
        fi
        echo "Typesense $version is healthy at $address."
        exit 0
    fi
    sleep 2
done

echo "Typesense $version failed its health check. Check docker compose logs typesense." >&2
exit 1
