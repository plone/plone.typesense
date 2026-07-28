# plone.typesense — Next Steps

_Written 2026-07-28 against branch `refac1`. Stages 0–9 have all landed, and
stage 10 is done but for 10.6. Read **[STATUS.md](STATUS.md)** first for what
is actually verified._

## Ground rules

1. **Never mark a step DONE without a test that fails before and passes after.**
   Earlier plan docs claimed completion for work that had been reverted. That
   mistake cost more time than the work itself.
2. **The acceptance gate is the whole suite:**
   ```sh
   .venv/bin/python -m pytest
   ```
   Baseline today: **491 passed, 46 skipped, 0 failed** with no Typesense
   server, and **537 passed, 0 skipped** against a real one — see
   [docs/testing.md](../docs/testing.md).
3. **One concern per commit**, so a revert like `b7ba5f9` can never again take
   out a dozen unrelated fixes at once.

---

## Stage 9 — Run it against a real Typesense server — **DONE**

Verified against Typesense 0.25.2 on 2026-07-28: **499 passed, 0 skipped**.
`test_real_typesense_contract.py` mirrors the fake-based end-to-end suites
against a live server, and `test_real_typesense_search.py` covers per-index
search with exact counts.

Confirmed against the real API: the shipped `ts_schema` is accepted with every
declared field intact; relevance sorting works with no `default_sorting_field`;
sorting on a `sort: true` string field works; `query_by_weights`, `infix` and
the `highlight_*` parameters are accepted; `filter_by` parses backticked values
containing spaces; `path_parents` does express a subtree query; permission
filtering holds; bulk import, update-by-query and delete all work.

Two things had to be fixed to get there, both in the test layer rather than the
add-on: the layer cached a client before it had written the host and port, and
the fixture assigned body text as a plain `str` to a RichText field, which
Plone's own `SearchableText` indexer skips.

Two things are still not covered, and have moved to stage 10: failover across
`additional_nodes`, and Typesense versions other than 0.25.2.

---

## Stage 10 — Scale, and the rest of resilience

| # | Task | State |
|---|---|---|
| 10.1 | Reindex a site with 100k objects through `@@typesense-reindex-collection` | **measured to 10k** |
| 10.2 | Measure a search round trip against the catalog equivalent | **DONE** |
| 10.3 | Decide whether `bulk_size` (default 50) is the right batch for import | **DONE** |
| 10.4 | Request count for a paged search | **DONE** |
| 10.5 | Failover across `additional_nodes` | **DONE** |
| 10.6 | Typesense versions other than 0.25.2 | open — needs a second server |

Everything below with a number in it comes from
`tests/test_real_typesense_timing.py`, run against Typesense 0.25.2 on another
host on 2026-07-28. Re-run it before quoting any of it:

```sh
TYPESENSE_TEST_SERVER=1 TYPESENSE_BENCH_DOCS=10000 \
    TYPESENSE_BENCH_ITERATIONS=8 .venv/bin/python -m pytest -s \
    src/plone/typesense/tests/test_real_typesense_timing.py
```

### 10.1 — Large reindexes — measured to 10k

Two things decided whether a large rebuild finishes, and both are fixed:
`reindex_site` streams ids out of the lazy catalog result instead of building
a set of every document id first, and `index_uids` calls `cacheGC()` after
each batch, because a savepoint keeps a transaction going without shrinking
the ZODB object cache. `catalog_uids()` still exists and is still a set, for
`synchronize()`, which diffs both sides and cannot stream that.

Both were previously tested by observation. Now they are tested by scale —
10 001 objects, rebuilt against a real server:

| | |
|---|---|
| wall clock | **14.0 s** |
| throughput | **714 objects/s** |
| resident memory before | 616.9 MB |
| resident memory after | **616.9 MB** (+0.0 kB/object) |

The memory number is the one that matters, and it is the whole point of the
streaming work: a rebuild that held the site would have grown by hundreds of
megabytes over 10 000 objects. It grew by nothing measurable. Throughput also
went *up* slightly with size (574 obj/s at 100, 739 at 2 000, 714 at 10 000),
which is what a per-batch cost with no per-site cost looks like.

**The `uuidToObject` question is settled, and the answer is no.** `index_uids`
resolves each object with `uuidToObject` rather than using the brain the walk
already holds. That lookup costs **0.021 ms** per object against **1.077 ms**
for extracting every index value — **1.9%** of the work, and the same 1.9% at
100, 2 000 and 10 000 objects. Refactoring `IndexProcessor.get_data` to take
an object would buy about 2% of a rebuild in exchange for changing the
signature every caller uses. Not worth it. This item is closed, not deferred.

What is still extrapolation: 100k. At 714 objects/s and flat memory a 100k
rebuild is about two and a half minutes, but nobody has run one.

### 10.2 — What a search costs, against the catalog it replaces — done

The premise of this package is that Typesense is cheaper than a ZODB catalog.
Until now that premise had never been put on a clock — 10.4 counted requests,
which says nothing about how long one takes. `TestSearchRoundTrip` asks both
engines the same four questions over the same corpus, and asserts first that
they return the *same documents*, because otherwise the timings compare two
different questions.

Median milliseconds, same site, same query, corpus growing:

| | 100 | 2 000 | 10 000 |
|---|---|---|---|
| Typesense: count them all | 10.36 | 10.56 | **5.77** |
| `portal_catalog`: count them all | 0.17 | 0.63 | **2.88** |
| Typesense: first page of 20, sorted | 13.21 | 12.46 | **8.46** |
| `portal_catalog`: first page of 20, sorted | 0.22 | 0.94 | **4.33** |
| Typesense: read every result | 20.31 | 311.42 | **2 189** |
| `portal_catalog`: read every result | 0.38 | 6.54 | **40.79** |

Four things this says:

1. **Typesense's cost does not grow with the corpus; the catalog's does.**
   Across a 100× growth Typesense stayed inside a 5–13 ms band — the
   run-to-run variation is larger than the corpus effect — while the catalog
   went from 0.17 ms to 2.88 ms, roughly linear in the number of *matching*
   documents. A bare round trip that matches everything and returns one
   document is 1.55 ms, so most of a Typesense search is the block of
   `bulk_size` documents it brings back, not the search.
2. **On the median the catalog is still ahead at 10 000** — about 2×, down
   from ~50× at 100. Where the curves cross is past anything measured here,
   and claiming a crossover point from three points would be arithmetic
   dressed up as evidence.
3. **The tails have already crossed.** At 10 000 the catalog's p95 for a
   sorted first page is **170 ms — 39× its own median**; Typesense's is
   11.87 ms, 1.4× its median. The catalog's tail is BTree and cache work that
   grows with the site. Typesense's is a network hop that does not care how
   much content there is. Median latency is what benchmarks show; p95 is what
   users feel.
4. **Reading a whole result set is where Typesense loses badly**: 2 189 ms
   against 40.79 ms for 10 000 results, ~54×. That is 200 bucket requests at
   `bulk_size` 50, plus a brain resolved per result. Anything that walks an
   entire result set — an export, a sitemap, a migration — should go to
   `portal_catalog`, not through the patched search.

And one caveat that runs the other way, worth stating because it is large:
the catalog side of every row above runs on a `DemoStorage` held entirely in
RAM, with a fully warm object cache, in a single process with nothing else
happening. That is the best case a ZODB catalog ever gets, and no production
site is in it. The Typesense side, meanwhile, pays a real network hop to
another machine. These numbers flatter the catalog.

### 10.3 — Two batch sizes, not one — done

`bulk_size` was the number of documents in an import request *and* the number
of results a search fetches at once. Those want opposite things: big batches
are what make a rebuild bearable, and a big search page makes every search
transfer documents nobody asked for. Indexing now has `index_batch_size`
(default 100) and `bulk_size` keeps only its search meaning. Profile version
3, with an upgrade step; a site that has not run it falls back to `bulk_size`.

Whether 100 is the right default is still unmeasured — that is 10.2. What is
settled is that no single value could have been right for both jobs.

### 10.4 — What a page of results costs — done

Measured in `tests/test_search_request_count.py`, batched through
`plone.batching.Batch` the way Plone's search page does it:

- the first page costs **one** request — the search that counts the results
  is the same one that returns the first bucket;
- any later page costs **two**, and it is two whether the user is on page 3
  or page 300;
- walking a whole result set costs one request per bucket and nothing per
  result.

The extra request on a later page is the price of learning `found` before
knowing which window will be asked for. It does not grow with depth, so it
was left alone.

### 10.5 — Failover — done

`tests/test_failover.py` runs two protocol fakes sharing one collection store
and stops one mid-flight. With the primary gone a search still answers and
answers on the other node, a lazily fetched second page fails over too, a
write reaches the cluster, and a node already known to be down is not tried
again. `num_retries=0` means no failover at all, and the catalog fallback
carries the site instead.

Two limits worth knowing. This is failover against fakes, not against a real
cluster — no replication, no split brain, no partial failure. And
`retry_interval_seconds` is inert: `typesense` 2.0.0 never sleeps between
retries, it only rotates to the next node. The control panel field still
reaches the client, which does nothing with it.

### What is blocked, and why

Only 10.6. A Typesense 0.25.2 server is reachable now, and the whole suite —
**537 passed, 0 skipped** — was run against it on 2026-07-28, but it is the
same 0.25.2 every earlier run used. Settling 10.6 needs a *second* server on
a different version, which means a second container:

```sh
docker run -d --name typesense-27 -p 8109:8108 \
    -v /tmp/typesense-27:/data typesense/typesense:27.1 \
    --data-dir /data --api-key=xyz
TYPESENSE_TEST_SERVER=1 TYPESENSE_PORT=8109 .venv/bin/python -m pytest
```

A v30 image would be worth more than a v27 one: the pinned client
(`typesense>=2.0,<3`) warns that some of the APIs it uses are deprecated
there, and that warning is the whole reason 10.6 exists.

This box has neither a container runtime nor a route to `dl.typesense.org` or
Docker Hub, so the container has to be started elsewhere; anything reachable
over the network will do, via the `TYPESENSE_*` variables in
[docs/testing.md](../docs/testing.md).

---

## Deferred backlog

Real ideas, none of them blocking. Kept here so they are not lost.

- **Async indexing queue** (Redis/RQ, two priorities, retry) so large edits do
  not block the request. collective.elasticsearch has this; it matters at scale.
  This is the last remaining parity gap.
- **Collection rename / zero-downtime schema migration** using export/import
  plus alias switching — dual-write to old and new collections during the
  switch. (`_get_next_aliased_collection_name` is the start of this.)
- **Field-level read permissions** — exclude fields with field-level
  permissions from the main collection; serve them separately.
- **Scoped search keys** — `scoped_search.py` is written and its view is
  registered at `@@typesense-scoped-search-key`, and the `search_api_key`
  control panel field exists. It has no integration test and has never been
  used from a browser client.
- **Synonyms** — `synonyms.py` is written and never called; needs a control
  panel field and a sync hook.
- **Faceted search API** — fields are marked `facet: true`; no aggregation API
  is exposed. (`test_facets.py` was deleted with the rest of the reverted work;
  write it fresh against whatever API gets designed.)
- **Semantic / vector search** via Typesense embeddings.
- **Query result caching** with a configurable TTL.
- **OCR for images**, and a Tika transform for office documents, so
  `blob_extraction.py` has less to do. See `docs/blob-indexing.md`.

---

## Reference

- `specs/indexing-strategies.md` — the design intent for Typesense-only vs
  catalog indexes.
- `docs/testing.md` — how to run both halves of the suite, and the
  `TYPESENSE_*` variables that aim it at a real server.
- `docs/blob-indexing.md` — which host binaries and Python extras make file
  content searchable.
- `TODO.md` — the original design intentions.
- `src/plone/typesense/tests/fake_typesense.py` — the Typesense-protocol fake,
  including its `filter_by` evaluator and schema validator.
- collective.elasticsearch — the reference implementation this is modelled on.
