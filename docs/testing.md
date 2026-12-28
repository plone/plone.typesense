# Running the tests

```sh
.venv/bin/python -m pytest
```

That is **544 passed, 69 skipped**. 66 of the skips are the tests that need a real
Typesense server, 3 need `pdftotext` or optional PDF and Word libraries; everything else runs against an in-process fake
(`src/plone/typesense/tests/fake_typesense.py`) that speaks the Typesense wire
protocol, evaluates `filter_by` and `sort_by`, and validates collection schemas
and documents against the rules Typesense documents.

Two suites use the fake for more than correctness:

- `test_failover.py` runs **two** fakes sharing one document store and stops
  one of them mid-flight, which is what `additional_nodes` is for. Stopping a
  fake closes its open connections, not just its listening socket — without
  that a "stopped" node keeps answering on the client's keep-alive connection
  and the tests prove nothing.
- `test_search_request_count.py` counts the HTTP requests a page of results
  costs. Correctness tests pass just as happily when a result set issues one
  request per result.

## Against a real Typesense server

The fake proves what Plone sends and that it satisfies the rules Typesense
*documents*. Only a real server proves the rules it *applies* — so before
trusting a release, run the suite against one.

```sh
./start-typesense.sh          # needs docker or podman

TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest
```

That is **610 passed, 3 skipped**, run on 2026-12-28 against Typesense 30.1.
Do it again before a release: a fake cannot tell you that a real server has
started rejecting something.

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
- `test_real_typesense_timing.py` — what a search and a rebuild *cost*, and
  that Typesense and `portal_catalog` return the same documents for the same
  query. See below.

Verified against **Typesense 0.25.2**.

## Measuring, rather than testing

`test_real_typesense_timing.py` is the one module here that prints more than
it asserts. Wall-clock assertions do not belong in a suite that has to pass on
a busy laptop, so it asserts only what stays true on a slow machine — that
both engines return the same documents, that a rebuild indexes everything —
and prints the rest.

```sh
TYPESENSE_TEST_SERVER=1 TYPESENSE_BENCH_DOCS=10000 \
    TYPESENSE_BENCH_ITERATIONS=8 .venv/bin/python -m pytest -s \
    src/plone/typesense/tests/test_real_typesense_timing.py
```

| Variable | Default | Meaning |
|---|---|---|
| `TYPESENSE_BENCH_DOCS` | `100` | Documents in the corpus. Every test builds its own, so the run time is roughly four times one build. |
| `TYPESENSE_BENCH_ITERATIONS` | `20` | Timed repetitions per query, after a discarded warm-up. Lower it when the corpus is large. |

`-s` matters, or pytest swallows the tables. At the default 100 documents the
four tests add about 10 seconds to a real-server run; 10 000 documents takes
about 16 minutes, nearly all of it creating Plone content.

What the numbers said the last time they were taken is written up under stages
10.1 and 10.2 of [plans/NEXT-STEPS.md](../plans/NEXT-STEPS.md) — including the
caveat that the catalog side of the comparison runs on an all-in-RAM
`DemoStorage` with a warm cache, and is therefore flattered.

## Robot acceptance tests

Robot tests are driven by zope.testrunner and a live ZServer, not pytest:

```sh
bin/test -s plone.typesense --all
```

They are excluded from pytest collection in the root `conftest.py`.
