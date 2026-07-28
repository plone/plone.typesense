# plone.typesense — Implementation Status

_Last verified: 2026-07-28, branch `refac1` @ `9908105`, against Typesense 0.25.2_

> **How this file is maintained.** Every claim below was verified by running
> code, not by reading a plan. If you change something, re-run the suites named
> in [Evidence](#evidence) and update this file in the same commit. An earlier
> version of this document claimed Phases 0–4 "COMPLETE" and "441 tests
> passing"; none of it was true, because commit `b7ba5f9` reverted the
> implementation but left the plan docs and tests behind. Do not mark anything
> DONE here without a passing test.

## One-line summary

The loop is closed: content written in Plone reaches Typesense, and
`portal_catalog` searches are answered by Typesense. Every stage of
`NEXT-STEPS.md` has landed, and the whole integration has now been verified
against a **real Typesense server**, not only the protocol fake. What remains
unmeasured is performance — see [What is still unproven](#what-is-still-unproven).

---

## Evidence

| Suite | Command | Result |
|---|---|---|
| Everything, no server | `.venv/bin/python -m pytest` | **457 passed, 42 skipped** |
| End-to-end indexing | `pytest src/plone/typesense/tests/test_end_to_end_indexing.py` | **15 passed** |
| End-to-end search | `pytest src/plone/typesense/tests/test_end_to_end_search.py` | **19 passed** |
| End-to-end lifecycle | `pytest src/plone/typesense/tests/test_end_to_end_lifecycle.py` | **5 passed** |
| Schema contract | `pytest src/plone/typesense/tests/test_schema_contract.py` | **16 passed** |
| Against a real server | `TYPESENSE_TEST_SERVER=1 pytest` | **499 passed, 0 skipped** |
| Real-server contract | `pytest .../test_real_typesense_contract.py` | **33 passed** |
| Real-server search | `pytest .../test_real_typesense_search.py` | **9 passed** |

Without a server the 42 real-server tests skip, so the suite still runs
anywhere. See [docs/testing.md](../docs/testing.md) for how to point them at a
server.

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
| Multi-node failover and retries | ⚠️ configurable, never exercised against a cluster |

Every row above except the last is verified against **both** the fake and a
real Typesense 0.25.2 server.

---

## What is still unproven

The behaviour above is verified. What is not:

- **Performance at any scale.** No load has ever been put through this. The
  premise of the package is that Typesense is cheaper than a ZODB catalog, and
  that premise is still unmeasured.
- **Failover across `additional_nodes`, and the retry settings.** They are
  configurable and passed to the client, but have never been exercised against
  a cluster or a node that goes away mid-search.
- **Typesense versions other than 0.25.2.** The pinned client is
  `typesense>=2.0,<3`, which warns that some APIs it uses are deprecated on
  v30+.
- **Large reindexes.** `maintenance.catalog_uids()` holds every UID in memory
  at once, which is fine for a test site and unproven for a large one.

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
| `maintenance.py` | `reindex_site` / `synchronize`, used by views and services |
| `blob_extraction.py` | Called as a fallback where `portal_transforms` has no path |
| `filters.py` | `TypesenseFilterBuilder`, used by every filter-producing index |
| `synonyms.py` | Complete, still never called, no control panel field |
| `scoped_search.py` | Complete; view registered; no integration test |
| `views/` | All four registered, `cmf.ManagePortal` + CSRF on the three writers |
| `browser/search.py` | Registered as `@@typesense-search` |
| `setuphandlers.py` | Creates the collection on install, drops it on uninstall |
| `upgrades.py` | Registered; profile version 2 |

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
