# plone.typesense

Typesense search engine integration for Plone

Features
--------

- Indexes all content of a Plone site in Typesense, with permissions, and keeps it up to date with
  every change of `portal_catalog`.
- Takes over indexes of `portal_catalog`: their data only exists in Typesense then. We recommend
  this for `SearchableText`, `Title` and `Description`, which makes the database smaller and saving
  faster. See [docs/replacing-indexes.md](docs/replacing-indexes.md).
- Returns the same results as `portal_catalog`. The search page, collections, `plone.api`,
  `plone.restapi` and add-ons keep working without a change.
- The best matches come first, with the text around the found words if you like.
- Every other index stays in `portal_catalog` and keeps answering its queries. Typesense has its
  values as well, for queries that combine both and for clients that ask Typesense directly.
- The schema of the collection follows the indexes of the catalog. The control panel can add
  options such as facets.
- Remembers changes that were saved while Typesense was down, and sends them later.

Goals
-----

plone.typesense is meant to be a full Plone integration, including permissions/roles.
You will be able to query Typesense directly from a client and also get all data from there.
This much faster than querying Plone which queries Typesense and you have the full query power of Typesense.
But everything inside Plone will work as expected, this includes searching and listing content via Plone's internal Python API's. So plone.api and restapi should have all known API calls.
They are limited to what Plone offers with the default search though.


Installation
------------

```sh
uv add plone.typesense
```

### One server, separate credentials for each site

Installing the package or activating the add-on does not administer the host. The
wheel and source installation both provide `plone-typesense`. Use a trusted,
root-owned installation for the following commands on a Linux host with systemd,
Docker Engine, Compose v2, OpenSSL, curl and jq. Substitute the actual Plone unit.

```sh
plone-typesense install-server
plone-typesense provision --deployment prod --site-path /News --site-slug news \
  --plone-unit example-worker.service
systemctl daemon-reload
systemctl restart example-worker.service
```

`install-server [directory]` installs one loopback Typesense server with a daily
same-major update timer. It retains existing data and the bootstrap key in
`/opt/docker/typesense/.env` (root, `0600`). Never give that file to Plone.
For another directory use `provision --env-file /absolute/path/.env`. Provisioning
uses `TYPESENSE_PORT` there (default 8108). Use the physical Plone site path,
not a virtual host URL. Repeat for each site with a unique deployment/slug pair.
Repetition preserves existing keys. The command writes a `LoadCredential` drop-in,
not a restart. Restart every worker that reads the file.

The worker reads `$CREDENTIALS_DIRECTORY/typesense.json` from systemd. For development
or non-systemd jobs omit `--plone-unit`, use `--credentials /absolute/path/typesense.json`
and set `PLONE_TYPESENSE_CREDENTIALS` to that file. Keep it private (`0600`) and
outside the checkout. The systemd directory takes precedence. There is no registry,
`TYPESENSE_API_KEY` or default collection fallback. Missing, invalid or ambiguous
mappings prevent a connection. [Testing](docs/testing.md) includes a disposable setup.

```json
{
  "endpoint": "http://127.0.0.1:8108",
  "sites": {
    "/News": {"alias": "prod-news-content", "index_key": "<index>", "alias_key": "<aliases>"}
  }
}
```

The generated file also records `key_ids` and a random `grant_id`. Repeating or
rotating verifies these against live keys and their permissions. If ownership
cannot be verified after a restore or revocation, reconcile the server and file
before retrying or provision a fresh namespace and rebuild. Never reuse a stale
file to claim existing collections. Optional `additional_nodes` is a top-level
list of trusted origins of the same cluster. `--browser-search` adds a `search_key`
for [scoped browser search](docs/browser-search.md), disabled by default.
The index and optional search key allow only numbered collections such as
`prod-news-content-1`. Typesense 30.2 does **not** isolate alias management by
collection. The trusted connector alone uses an alias-only key with server-wide
alias permissions. It validates the alias and target before using physical names.
Keep the entire namespace reserved. Do not grant customers server-side code
execution, file access or control over physical site roots. The process and its
service account must be trusted with all mapped sites. A shared process does not
isolate untrusted code.

### Upgrade or rotate

On an existing site, provision new namespaces before updating. Keep customers out
until you have upgraded the add-on to **profile 5** and rebuilt. The upgrade removes
both old keys and the server, node and collection settings without copying them.
It preserves search and indexing settings. Custom schema fields cannot use
`reference` or `embed`. Rebuild and verify each site before retiring old indexes.
Revoke old keys even if the registry is now empty: ZODB history and backups remain.

For later changes repeat `provision` with `--rotate`. Use `--browser-search` or
`--no-browser-search` to change browser access. Restart all workers, check search,
indexing and rebuild, then revoke the previous numeric key IDs through the
[Typesense key API](https://typesense.org/docs/30.2/api/api-keys.html). Revoke
leaked keys immediately. Review keys after interrupted provisioning. Uninstall
removes only the mapped alias and current collection, not the issued keys.


### Searching inside files

The text inside an uploaded PDF or office document only reaches Typesense if
something can turn it into plain text. Plone does this itself through
`portal_transforms`, which needs host binaries — `poppler-utils` for PDF, an
office converter for `.docx`. Where none is available, install the pure-Python
fallback:

```sh
uv add "plone.typesense[blobs]"
```

See [docs/blob-indexing.md](docs/blob-indexing.md) for the full matrix.


Usage
-----

1. After provisioning, install the add-on in Site Setup, enable Typesense and run
   "clear and rebuild" in its control panel. Verify the count and search results.
2. Follow the button "choose indexes" and move `SearchableText`, `Title` and `Description`.

| Page | Purpose |
| --- | --- |
| `@@typesense_controlpanel-controlpanel` | Test the connection and configure schema and search settings |
| `@@typesense-indexes` | Move indexes to Typesense, or back to the catalog |
| `@@typesense-sync` | Find missing, outdated and superfluous documents and repair them |
| `@@typesense-reindex-collection`, `@@typesense-convert` | Build the collection again |
| `@@typesense-scoped-search-key` | A key for a browser that searches Typesense directly |

With a key from `@@typesense-scoped-search-key` a browser only finds what its user may see, see
[Searching Typesense from the browser](docs/browser-search.md). Typesense does not get fields that
have their own read permission. The hits name them, and `@private-fields` returns their values to
those who may read them. The import of a profile fails if it leaves such a field in
`portal_catalog`, which does not check the permission.

Uninstalling the add-on, or switching Typesense off in the control panel, fills the indexes of the
catalog again first.


Authors
-------

Maik Derstappen, [derico.de](https://derico.de), <md@derico.de>


Contributors
------------

See [CONTRIBUTORS.md](CONTRIBUTORS.md).


Contribute
----------

- [Development](DEVELOP.md)
- [Changelog](CHANGELOG.md)
- Issue Tracker: https://github.com/plone/plone.typesense/issues
- Source Code: https://github.com/plone/plone.typesense


Support
-------

If you are having issues, please let us know.


License
-------

The project is licensed under the [GPLv2](LICENSE.md).
