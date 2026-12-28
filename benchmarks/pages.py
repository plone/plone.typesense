"""Time whole pages of a running site, and write the medians to a JSON file.

    python benchmarks/pages.py <site url> <user:password> <result.json> [name=path ...]

Without own paths it uses pages that every Plone site has.  The user needs the Editor role.
"""

import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

RUNS = 15
WARM_UP = 3
VISITOR = {
    "home page": "",
    "search page": "@@search?SearchableText=forschung",
    "search page, two words": "@@search?SearchableText=studium+und",
    "search page, by date": "@@search?SearchableText=forschung&sort_on=Date&sort_order=reverse",
    "live search": "@@ajax-search?SearchableText=forsch",
    "REST search": "@search?SearchableText=forschung",
    "sitemap": "sitemap",
}
EDITOR = {
    "folder contents": "folder_contents",
    "listing of the folder contents": (
        '@@getVocabulary?name=plone.app.vocabularies.Catalog&query={"criteria":[{"i":"path"'
        ',"o":"plone.app.querystring.operation.string.path","v":"/::1"}],"sort_on":'
        '"getObjPositionInParent","sort_order":"ascending"}&batch={"page":1,"size":15}'
        '&attributes=["UID","Title","portal_type","review_state","ModificationDate"]'
    ),
    "search in the content browser": (
        "@@getVocabulary?name=plone.app.vocabularies.Catalog&query="
        '{"criteria":[{"i":"SearchableText","o":"plone.app.querystring.operation.string.contains"'
        ',"v":"forsch*"}]}&batch={"page":1,"size":15}&attributes=["UID","Title","path"]'
    ),
    "REST search with all fields": "@search?SearchableText=forschung&fullobjects=1&b_size=10",
}


def measure(url, credentials, visitor, editor):
    results = {}
    json_header = {"Accept": "application/json"}
    for user, pages in (("visitor", visitor), ("editor", editor)):
        auth = tuple(credentials.split(":")) if user == "editor" else None
        with httpx.Client(auth=auth, timeout=60, follow_redirects=True) as client:
            for name, path in pages.items():
                headers = json_header if path.startswith("@search") else {}
                times = []
                for run in range(WARM_UP + RUNS):
                    started = perf_counter()
                    response = client.get(f"{url}/{path}", headers=headers)
                    times.append((perf_counter() - started) * 1000)
                    response.raise_for_status()
                results[f"{user}: {name}"] = {
                    "ms": median(times[WARM_UP:]),
                    "first": times[0],
                    "size": len(response.content),
                }
    return results


if __name__ == "__main__":
    url, credentials, target, *paths = sys.argv[1:]
    own = dict(path.split("=", 1) for path in paths)
    results = measure(url.rstrip("/"), credentials, own | VISITOR, EDITOR)
    Path(target).write_text(json.dumps(results, indent=1))
