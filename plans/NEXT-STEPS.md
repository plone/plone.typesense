# plone.typesense — Next Steps

_Written 2026-07-28 against branch `refac1` @ `14e2560`. Stages 0–9 have all
landed, and stage 10 is half done. Read **[STATUS.md](STATUS.md)** first for
what is actually verified._

## Ground rules

1. **Never mark a step DONE without a test that fails before and passes after.**
   Earlier plan docs claimed completion for work that had been reverted. That
   mistake cost more time than the work itself.
2. **The acceptance gate is the whole suite:**
   ```sh
   .venv/bin/python -m pytest
   ```
   Baseline today: **491 passed, 42 skipped, 0 failed** with no Typesense
   server. The last run against a real server was **499 passed, 0 skipped**
   at `9908105`, before the 34 tests added since — see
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
| 10.1 | Reindex a site with 100k objects through `@@typesense-reindex-collection` | **half done** |
| 10.2 | Measure a search round trip against the catalog equivalent | open — needs a server |
| 10.3 | Decide whether `bulk_size` (default 50) is the right batch for import | **DONE** |
| 10.4 | Request count for a paged search | **DONE** |
| 10.5 | Failover across `additional_nodes` | **DONE** |
| 10.6 | Typesense versions other than 0.25.2 | open — needs a server |

### 10.1 — Large reindexes — half done

Two things decided whether a large rebuild finishes, and both are fixed:
`reindex_site` streams ids out of the lazy catalog result instead of building
a set of every document id first, and `index_uids` calls `cacheGC()` after
each batch, because a savepoint keeps a transaction going without shrinking
the ZODB object cache. `catalog_uids()` still exists and is still a set, for
`synchronize()`, which diffs both sides and cannot stream that.

What remains is the run itself: a real site of that size against a real
server. Both changes are tested by observation rather than by scale — see
`TestReindexAtScale` in `tests/test_maintenance.py`.

One thing deliberately not changed: `index_uids` resolves each object with
`uuidToObject`, which is a catalog query per object even though the walk
already has the brain. On 100k objects that is 100k avoidable UID lookups,
and each is a BTree hit — worth measuring in 10.2 before refactoring
`IndexProcessor.get_data` to take an object.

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

10.2 and 10.6 both need a Typesense server, and this environment has neither
a container runtime nor a route to `dl.typesense.org`. `./start-typesense.sh`
is the way in wherever one is available.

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
