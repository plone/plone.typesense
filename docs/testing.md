# Running the tests

```sh
.venv/bin/python -m pytest
```

The real-server and Docker tests are opt-in. Two tests need optional PDF and Word libraries.
Most integration tests run against an in-process fake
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
./start-typesense.sh .venv/bin/python -m pytest -q
# Include the separate Docker provisioning contract on a Docker host:
PLONE_TYPESENSE_TEST_DOCKER=1 ./start-typesense.sh .venv/bin/python -m pytest -q
```

The helper starts Typesense 30.2 with Docker or Podman on a random loopback port,
passes `TYPESENSE_TEST_SERVER=1`, `TYPESENSE_PORT` and a temporary bootstrap key
only to the test command, then removes the container. Never use a persistent server:
tests create keys and replace collections. The real layer issues restricted application
keys for `plone-test-content` and uses private test files. Without explicit test inputs
it makes no connection. These variables are **not** Plone connection settings.

For interactive development run `./start-typesense.sh` without arguments. Keep that
terminal open. In a separate shell set `work` to the printed private directory and run:

```sh
.venv/bin/plone-typesense provision --deployment dev --site-path /Plone --site-slug plone \
  --env-file "$work/.env" --credentials "$work/typesense.json"
export PLONE_TYPESENSE_CREDENTIALS="$work/typesense.json"
```

Start the non-systemd Plone worker from this shell. Never source the bootstrap `.env`
into Plone. Stop the worker before pressing Ctrl-C in the server terminal.

### What the real-server suite covers

- `test_real_typesense_contract.py` — the shipped schema is accepted; full
  text, filters, negation, subtree queries, sorting, pagination, permission
  filtering, highlighting, bulk import, update-by-query and delete.
- `test_real_typesense_search.py` — searching Title, Description and
  SearchableText independently, with exact result counts.
- `test_real_typesense_timing.py` — what a search and a rebuild *cost*, and
  that Typesense and `portal_catalog` return the same documents for the same
  query. See below.

Verified against **Typesense 30.2**.

## Measuring, rather than testing

`test_real_typesense_timing.py` is the one module here that prints more than
it asserts. Wall-clock assertions do not belong in a suite that has to pass on
a busy laptop, so it asserts only what stays true on a slow machine — that
both engines return the same documents, that a rebuild indexes everything —
and prints the rest.

```sh
TYPESENSE_BENCH_DOCS=10000 TYPESENSE_BENCH_ITERATIONS=8 \
    ./start-typesense.sh .venv/bin/python -m pytest -s \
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
10.1 and 10.2 of [plans/NEXT-STEPS.md](https://github.com/plone/plone.typesense/blob/main/plans/NEXT-STEPS.md) — including the
caveat that the catalog side of the comparison runs on an all-in-RAM
`DemoStorage` with a warm cache, and is therefore flattered.

## Robot acceptance tests

Robot tests are driven by zope.testrunner and a live ZServer, not pytest:

```sh
bin/test -s plone.typesense --all
```

They are excluded from pytest collection in the root `conftest.py`.
