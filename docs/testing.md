# Running the tests

```sh
.venv/bin/python -m pytest
```

That is **457 passed, 42 skipped**. The skips are the tests that need a real
Typesense server; everything else runs against an in-process fake
(`src/plone/typesense/tests/fake_typesense.py`) that speaks the Typesense wire
protocol, evaluates `filter_by` and `sort_by`, and validates collection schemas
and documents against the rules Typesense documents.

## Against a real Typesense server

The fake proves what Plone sends and that it satisfies the rules Typesense
*documents*. Only a real server proves the rules it *applies* — so before
trusting a release, run the suite against one.

```sh
./start-typesense.sh          # needs docker or podman

TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest
```

That is **499 passed, 0 skipped**.

The server does not have to be local. Point the layer wherever it is:

| Variable | Default | Meaning |
|---|---|---|
| `TYPESENSE_TEST_SERVER` | unset | Must be set, or the real-server tests skip |
| `TYPESENSE_HOST` | `localhost` | |
| `TYPESENSE_PORT` | `8108` | |
| `TYPESENSE_PROTOCOL` | `http` | |
| `TYPESENSE_API_KEY` | `xyz` | An **admin** key; the tests create and drop collections |
| `TYPESENSE_COLLECTION` | `plone-typesense-test` | Dropped and recreated by every test |

```sh
TYPESENSE_TEST_SERVER=1 TYPESENSE_HOST=my-host TYPESENSE_API_KEY=secret \
    .venv/bin/python -m pytest src/plone/typesense/tests/test_real_typesense_contract.py -v
```

The tests skip rather than fail if the server does not answer, so setting
`TYPESENSE_TEST_SERVER=1` in a shell profile is safe.

> **The collection is dropped between tests.** Never point these at a
> collection you care about. `TYPESENSE_COLLECTION` defaults to a name nothing
> else should be using.

The same variables also feed the add-on itself at runtime: host, port, protocol
and the API key fall back to `TYPESENSE_*` when the control panel leaves them
blank, so a container image needs no GenericSetup profile of its own.

### What the real-server suite covers

- `test_real_typesense_contract.py` — the shipped schema is accepted; full
  text, filters, negation, subtree queries, sorting, pagination, permission
  filtering, highlighting, bulk import, update-by-query and delete.
- `test_real_typesense_search.py` — searching Title, Description and
  SearchableText independently, with exact result counts.

Verified against **Typesense 0.25.2**.

## Robot acceptance tests

Robot tests are driven by zope.testrunner and a live ZServer, not pytest:

```sh
bin/test -s plone.typesense --all
```

They are excluded from pytest collection in the root `conftest.py`.
