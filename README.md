===============
plone.typesense
===============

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

Start Plone and configure the typesense connection in the control panel.


Typesense
.........

This package requires a typesense search engine running.

You can run one by using `podman-compose` up or `docker compose up`.

Please read this for a [quick docker based setup](https://typesense.org/docs/guide/install-typesense.html#option-2-local-machine-self-hosting).

A nice UI is also available here: https://github.com/bfritscher/typesense-dashboard/releases


Searching inside files
......................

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

1. Enter the connection in the control panel, switch Typesense on and save. This creates the
   collection and fills it.
2. Follow the button "choose indexes" and move `SearchableText`, `Title` and `Description`.

| Page | Purpose |
| --- | --- |
| `@@typesense_controlpanel-controlpanel` | Connection, schema and search settings |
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

Put your name here, you deserve it!

- ?


Contribute
----------

- Issue Tracker: https://github.com/plone/plone.typesense/issues
- Source Code: https://github.com/plone/plone.typesense


Support
-------

If you are having issues, please let us know.


License
-------

The project is licensed under the GPLv2.
