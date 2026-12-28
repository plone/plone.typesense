# plone.typesense — Implementation Status

_Last verified: 2026-07-28, branch `refac1`. Every number here, real-server
ones included, was produced on that date against Typesense 0.25.2._

> **How this file is maintained.** Every claim below was verified by running
> code, not by reading a plan. If you change something, re-run the suites named
> in [Evidence](#evidence) and update this file in the same commit. An earlier
> version of this document claimed Phases 0–4 "COMPLETE" and "441 tests
> passing"; none of it was true, because commit `b7ba5f9` reverted the
> implementation but left the plan docs and tests behind. Do not mark anything
> DONE here without a passing test.

## One-line summary

The loop is closed: content written in Plone reaches Typesense, and
`portal_catalog` searches are answered by Typesense. Stages 0–9 of
`NEXT-STEPS.md` have landed and stage 10 is done but for 10.6, all of it
verified against a **real Typesense server** and not only the protocol fake.
Latency and rebuild cost are now measured too; what remains unmeasured is
behaviour under concurrent load — see
[What is still unproven](#what-is-still-unproven).

---

## Evidence

| Suite | Command | Result |
|---|---|---|
| Everything, no server | `.venv/bin/python -m pytest` | **491 passed, 46 skipped** |
| End-to-end indexing | `pytest src/plone/typesense/tests/test_end_to_end_indexing.py` | **15 passed** |
| End-to-end search | `pytest src/plone/typesense/tests/test_end_to_end_search.py` | **19 passed** |
| End-to-end lifecycle | `pytest src/plone/typesense/tests/test_end_to_end_lifecycle.py` | **5 passed** |
| Schema contract | `pytest src/plone/typesense/tests/test_schema_contract.py` | **16 passed** |
| Failover | `pytest src/plone/typesense/tests/test_failover.py` | **9 passed** |
| Search request count | `pytest src/plone/typesense/tests/test_search_request_count.py` | **13 passed** |
| Against a real server | `TYPESENSE_TEST_SERVER=1 pytest` | **537 passed, 0 skipped** |
| Real-server contract | `pytest .../test_real_typesense_contract.py` | **33 passed** |
| Real-server search | `pytest .../test_real_typesense_search.py` | **9 passed** |
| Real-server timing | `pytest -s .../test_real_typesense_timing.py` | **4 passed** — see [10.1 and 10.2](NEXT-STEPS.md) |

Without a server the 46 real-server tests skip, so the suite still runs
anywhere. See [docs/testing.md](../docs/testing.md) for how to point them at a
server.

Every real-server row was re-run on 2026-07-28 against Typesense 0.25.2,
including the 34 tests stage 10 added after `9908105` — which until then had
only ever run against the protocol fake.

The end-to-end suites drive a real Plone site against a real HTTP server
speaking the Typesense wire protocol (`tests/fake_typesense.py`). The fake
records every request, evaluates `filter_by` and `sort_by`, and validates
collection schemas and documents against the rules Typesense documents — so a
payload a real server would reject with a 400 fails a test here instead.

---

## Verified behaviour

| Behaviour | Status |
|---|---|
| Create content → document in Typesense | ✅ |
| Document keyed by Plone UUID (site root under `/`) | ✅ |
| Edit content → document updated | ✅ |
| Delete content → document removed | ✅ |
| Rename / move / copy → reindexed | ✅ |
| Workflow transition → `review_state` updated | ✅ |
| One edit produces exactly one write | ✅ |
| `SearchableText` can be dropped from `portal_catalog` | ✅ |
| Full text still reaches Typesense after the drop | ✅ |
| `portal_catalog.searchResults()` queries Typesense | ✅ |
| `CatalogTool` is patched | ✅ |
| Permission filtering (anonymous sees less than a Manager) | ✅ |
| `unrestrictedSearchResults` skips the permission filter | ✅ |
| Sorting, ascending and descending | ✅ |
| Pagination past the first bulk, and negative indexing | ✅ |
| Negation queries (`{"not": ...}`) | ✅ |
| Subtree queries (`path`, with `depth`) | ✅ |
| Typesense down → falls back to `portal_catalog` | ✅ |
| PDF / DOCX text content | ✅ via `[blobs]` extra or `portal_transforms` |
| Bulk import (one request per batch) | ✅ |
| Reindex / convert / sync views | ✅ |
| REST endpoints | ✅ |
| Multi-node failover and retries | ✅ against two fakes; ⚠️ never against a real cluster |
| A rebuild streams rather than collecting the whole site first | ✅ 10 001 objects, +0.0 MB resident |
| One page of search results costs one request, two past the first block | ✅ |
| A search costs the same whatever the corpus size | ✅ 5–13 ms from 100 to 10 000 documents |

Every row above except failover and the request-count row is verified against
**both** the fake and a real Typesense 0.25.2 server. Those two are verified
against the fake only, and failover is where that gap matters most: a fake
pair has no replication, no split brain and no partial failure.

---

## What is still unproven

The behaviour above is verified. What is not:

- **Concurrency.** Latency is now measured (see 10.1 and 10.2 in
  [NEXT-STEPS.md](NEXT-STEPS.md)) but load is not: every number comes from one
  process asking one question at a time. How either engine behaves under
  concurrent searches, or under searching while a rebuild runs, is unknown.
- **Whether Typesense is actually cheaper than the catalog.** Measured, and
  the honest answer at the sizes reachable here is *not yet, on the median*:
  at 10 000 documents `portal_catalog` answers a sorted first page in 4.33 ms
  against Typesense's 8.46 ms. Two things point the other way — Typesense's
  cost is flat in corpus size where the catalog's grows, and the catalog's p95
  is already 39× its median while Typesense's is 1.4× — but the median
  crossover is somewhere past 10 000 documents and has not been found. The
  catalog side also runs on an all-in-RAM `DemoStorage` with a warm cache,
  which is the best case it will ever have.
- **Failover against a real cluster.** A node that goes away mid-search is now
  covered, but by two protocol fakes sharing a document store. A real cluster
  replicates, partitions and fails partially; none of that is exercised.
- **`retry_interval_seconds`.** It reaches the client, and `typesense` 2.0.0
  does nothing with it: its retry path rotates to the next node without ever
  sleeping. The control panel field is inert on this client version.
- **Typesense versions other than 0.25.2.** The pinned client is
  `typesense>=2.0,<3`, which warns that some APIs it uses are deprecated on
  v30+.
- **A 100k reindex.** 10 001 objects rebuild in 14.0 s at 714 objects/s with
  no measurable memory growth, so the streaming and the `cacheGC()` between
  batches both do what they claim. 100k is arithmetic on those numbers — about
  two and a half minutes — not a run anybody has done.

---

## Module state

| Module | State |
|---|---|
| `queueprocessor.py` | Index, reindex (merged), unindex and delete all work |
| `global_utilities/typesense.py` | Connect, create, alias, bulk import, delete; multi-node and retries |
| `manager.py` | `search_results` routes and falls back; `_search` pages |
| `result.py` | Typesense response shape; brains resolved by path |
| `indexes.py` | `get_ts_filter` / `get_ts_query` emit Typesense parameters |
| `query.py` | Merges each index's contribution into one search payload |
| `mapping.py` | Imports and generates a schema from catalog indexes |
| `interfaces.py` | All referenced interfaces exist |
| `patches/` | Loaded from `configure.zcml` |
| `services/typesense.py` | Loaded; shares `maintenance.py` with the views |
| `maintenance.py` | `reindex_site` streams and batches on `index_batch_size`; `synchronize` diffs both sides |
| `blob_extraction.py` | Called as a fallback where `portal_transforms` has no path |
| `filters.py` | `TypesenseFilterBuilder`, used by every filter-producing index |
| `synonyms.py` | Complete, still never called, no control panel field |
| `scoped_search.py` | Complete; tested against a real server for several users |
| `views/` | All four registered, `cmf.ManagePortal` + CSRF on the three writers |
| `browser/search.py` | Registered as `@@typesense-search` |
| `setuphandlers.py` | Creates the collection on install, drops it on uninstall |
| `upgrades.py` | Registered; profile version 3 |

---

## Parity with collective.elasticsearch

| Area | c.elasticsearch | plone.typesense |
|---|---|---|
| Catalog search patches | ✅ | ✅ |
| Lifecycle patches | ✅ | ✅ |
| Delete / unindex | ✅ | ✅ |
| Query assembly | ✅ | ✅ |
| Result / brain mapping | ✅ | ✅ |
| Schema from catalog | ✅ | ✅ |
| Sync / convert views | ✅ | ✅ |
| REST API | ✅ | ✅ |
| Engine-only indexes | ✅ | ✅ |
| Binary file indexing | ✅ | ✅ |
| Upgrade steps | ✅ | ✅ |
| Async queue (Redis/RQ) | ✅ | ❌ still deferred |

---

## Where to go next

See **[NEXT-STEPS.md](NEXT-STEPS.md)**.
