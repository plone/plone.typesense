# plone.typesense — Implementation Status

_Last verified: 2026-07-27, branch `refac1` @ `b5d9e26`_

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
`NEXT-STEPS.md` has landed. It has **never run against a real Typesense
server** — see [What is still unproven](#what-is-still-unproven).

---

## Evidence

| Suite | Command | Result |
|---|---|---|
| Everything | `.venv/bin/python -m pytest` | **457 passed, 9 skipped** |
| End-to-end indexing | `pytest src/plone/typesense/tests/test_end_to_end_indexing.py` | **15 passed** |
| End-to-end search | `pytest src/plone/typesense/tests/test_end_to_end_search.py` | **19 passed** |
| End-to-end lifecycle | `pytest src/plone/typesense/tests/test_end_to_end_lifecycle.py` | **5 passed** |
| Schema contract | `pytest src/plone/typesense/tests/test_schema_contract.py` | **16 passed** |
| Against a real server | `TYPESENSE_TEST_SERVER=1 pytest .../test_real_typesense_search.py` | **9 skipped** — never run |

The 9 skips are all `test_real_typesense_search.py`. They skip unless
`TYPESENSE_TEST_SERVER=1` is set and a server answers on the configured host.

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

---

## What is still unproven

Everything above is verified against a protocol fake. The fake enforces the
rules Typesense **documents**; only a real server proves the rules Typesense
**applies**. Before calling this an alpha, run:

```sh
./start-typesense.sh                     # needs docker or podman
TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest \
    src/plone/typesense/tests/test_real_typesense_search.py -v
```

Specifically unproven:

- That the shipped `ts_schema` is accepted. The fake validates field types,
  `default_sorting_field` and nested objects, but not every constraint.
- That `query_by_weights`, `infix` and `highlight_*` behave as expected.
- Failover across `additional_nodes`, and the retry settings.
- Performance at any scale. No load has ever been put through this.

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
