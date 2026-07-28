# plone.typesense — Implementation Status

_Last verified: 2026-07-28, branch `refac1` @ `14e2560`. The real-server
numbers are from `9908105`, the last commit run against Typesense 0.25.2._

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
`NEXT-STEPS.md` have landed and were verified against a **real Typesense
server**, not only the protocol fake; stage 10 is half done. What remains
unmeasured is performance — see [What is still unproven](#what-is-still-unproven).

---

## Evidence

| Suite | Command | Result |
|---|---|---|
| Everything, no server | `.venv/bin/python -m pytest` | **491 passed, 42 skipped** |
| End-to-end indexing | `pytest src/plone/typesense/tests/test_end_to_end_indexing.py` | **15 passed** |
| End-to-end search | `pytest src/plone/typesense/tests/test_end_to_end_search.py` | **19 passed** |
| End-to-end lifecycle | `pytest src/plone/typesense/tests/test_end_to_end_lifecycle.py` | **5 passed** |
| Schema contract | `pytest src/plone/typesense/tests/test_schema_contract.py` | **16 passed** |
| Failover | `pytest src/plone/typesense/tests/test_failover.py` | **9 passed** |
| Search request count | `pytest src/plone/typesense/tests/test_search_request_count.py` | **13 passed** |
| Against a real server | `TYPESENSE_TEST_SERVER=1 pytest` | **499 passed, 0 skipped** — at `9908105` |
| Real-server contract | `pytest .../test_real_typesense_contract.py` | **33 passed** — at `9908105` |
| Real-server search | `pytest .../test_real_typesense_search.py` | **9 passed** — at `9908105` |

Without a server the 42 real-server tests skip, so the suite still runs
anywhere. See [docs/testing.md](../docs/testing.md) for how to point them at a
server.

The three real-server rows have **not** been re-run since `9908105`: the 34
tests added for stage 10 all drive the protocol fake, and no server has been
reachable since. Run them before trusting a release.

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
| A rebuild streams rather than collecting the whole site first | ✅ |
| One page of search results costs one request, two past the first block | ✅ |

Every row above except the last three is verified against **both** the fake
and a real Typesense 0.25.2 server. The last three are verified against the
fake only, and the failover row is the one where that gap matters most: a
fake pair has no replication, no split brain and no partial failure.

---

## What is still unproven

The behaviour above is verified. What is not:

- **Performance at any scale.** No load has ever been put through this. The
  premise of the package is that Typesense is cheaper than a ZODB catalog, and
  that premise is still unmeasured. What *is* measured is request counts, which
  is a different claim: it says nothing about how long a request takes.
- **Failover against a real cluster.** A node that goes away mid-search is now
  covered, but by two protocol fakes sharing a document store. A real cluster
  replicates, partitions and fails partially; none of that is exercised.
- **`retry_interval_seconds`.** It reaches the client, and `typesense` 2.0.0
  does nothing with it: its retry path rotates to the next node without ever
  sleeping. The control panel field is inert on this client version.
- **Typesense versions other than 0.25.2.** The pinned client is
  `typesense>=2.0,<3`, which warns that some APIs it uses are deprecated on
  v30+.
- **A large reindex end to end.** The two things that decided whether one
  finishes are fixed and tested — it streams the ids, and it hands the ZODB
  cache back between batches — but no site of that size has been run through
  it.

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
| `scoped_search.py` | Complete; view registered; no integration test |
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
