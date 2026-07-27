# plone.typesense — Implementation Status

_Last verified: 2026-07-27, branch `refac1` @ `9d06213`_

> **How this file is maintained.** Every claim below was verified by running code,
> not by reading a plan. If you change something, re-run the suites named in
> [Evidence](#evidence) and update this file in the same commit. The previous
> version of this document claimed Phases 0–4 "COMPLETE" and "441 tests passing";
> none of that was true, because commit `b7ba5f9` ("Simplify codebase back to
> alpha baseline") reverted the implementation but left the plan docs and tests
> behind. Do not mark anything DONE here without a passing test.

## One-line summary

The **write path works** (create/edit content → document in Typesense). The
**read path has never run** — the catalog patches are not loaded, and the query
layer is still Elasticsearch code that does not import. Treat this as a
pre-alpha spike, not an alpha.

---

## Evidence

| Suite | Command | Result |
|---|---|---|
| End-to-end (new) | `pytest src/plone/typesense/tests/test_end_to_end_indexing.py` | **7 passed, 6 failed, 2 skipped** |
| Existing package suite | `pytest src/plone/typesense/tests/` | **247 failed, 169 passed**, 5 modules fail to collect |
| Top-level suite | `pytest tests/` | **fails at import** — `conftest.py` imports `FUNCTIONAL_TESTING`, `testing.py` defines `PLONE_TYPESENSE_FUNCTIONAL_TESTING` |

The end-to-end suite (`tests/test_end_to_end_indexing.py` + `tests/fake_typesense.py`)
drives a real Plone site against a real HTTP server speaking the Typesense wire
protocol, and asserts on what Plone actually sends. It is the source of truth for
the table below.

---

## Verified behaviour

| Behaviour | Status |
|---|---|
| Create content → document appears in Typesense | ✅ works |
| Document keyed by Plone UUID | ✅ works |
| Edit content → document updated | ✅ works |
| Upload file → indexed at all | ✅ works |
| `text/plain` file **content** reaches Typesense | ✅ works |
| `SearchableText` can be dropped from `portal_catalog` | ✅ works |
| Content still indexes after dropping it | ✅ works |
| Delete content → document removed | ❌ orphan left in Typesense |
| `SearchableText` reaches Typesense after catalog drop | ❌ full text stored nowhere |
| `portal_catalog.searchResults()` queries Typesense | ❌ never issues a search |
| `CatalogTool` is patched | ❌ not patched at all |
| `ts_only_indexes` is populated | ❌ resolves to `set()` |
| PDF / DOCX text content | ⚠️ needs `portal_transforms` binaries; no fallback wired |

---

## Root cause of most of it

`utils.py:15` calls `registry.forInterface(ITypesenseControlpanel, check=False)`
**without `prefix=`**. The registry data is correct; the accessor reads the wrong
keys, so every setting read through `get_settings()` returns `None`:

```text
forInterface(no prefix).ts_only_indexes   = None
forInterface(prefix=...).ts_only_indexes  = ['Title', 'Description', 'SearchableText']
```

This alone breaks the two headline features — Typesense-only indexes, and the
gate that decides whether a query goes to Typesense at all.

---

## Module state

| Module | State |
|---|---|
| `queueprocessor.py` | Indexing works. `unindex()` is a `print` stub; `commit_ts()` has no delete branch; `pprint`/`print` of full payloads in the hot path |
| `global_utilities/typesense.py` | Connect / create collection / alias / upsert work. `delete()` filter syntax malformed; `TypesenseError(BaseException)`; `test_connection()` uses exception classes removed in `typesense` 2.x |
| `manager.py` | References `self.active` and `self.raise_search_exception` — neither exists. `get_record_by_path()` is dead ES code |
| `result.py` | Still Elasticsearch: ES response shape, non-existent `manager._search()`, `key.end`, `brain["…"] =`, undefined `highlight_threshold` |
| `indexes.py` | Value extraction works. `get_query()` still emits Elasticsearch query DSL |
| `query.py` | **Does not import** — `getIndex` (is `get_index`), `IQueryAssembler` missing |
| `mapping.py` | **Does not import** — `IMappingAdapter` / `IMappingProvider` missing |
| `interfaces.py` | Missing `IQueryAssembler`, `IMappingAdapter`, `IMappingProvider`, `IReindexActive` |
| `patches/__init__.py` | Written, plausible — **never loaded**, `.patches` not included in ZCML |
| `services/typesense.py` | Written — **never loaded**, `.services` not included in ZCML |
| `subscribers/index_in_typesense.py` | `print()` stub |
| `blob_extraction.py` | Complete and never called by anything |
| `filters.py` | `TypesenseFilterBuilder` complete and never used |
| `synonyms.py` | Complete, never called, no control-panel field |
| `scoped_search.py` | Complete; its view is not registered |
| `views/` | Only `typesense-reindex-collection` registered — and it passes Plone objects where dicts are expected, double-indexes each batch, calls `self.index()`, and is `zope2.View` (any user can trigger a full reindex). `sync`, `convert`, `scoped_search_key` **not registered** — the URLs in README.md 404 |
| `browser/search.py` | Not registered |
| `setuphandlers.py` | `post_install` / `uninstall` are empty stubs |
| `upgrades.py` | Functions exist, **no `upgradeStep` registered**; `metadata.xml` is version 1000 while `upgrade_to_2` implies 2 |
| `src/plone/__init__.py` | Legacy `declare_namespace` — **package cannot be imported after `uv pip install -e .`** |

---

## Parity with collective.elasticsearch

The architecture is a faithful copy of it and is the right model: `IndexProcessor`
as an `IIndexQueueProcessor` utility, monkey-patched `CatalogTool`, a
`QueryAssembler` adapter, a `BrainFactory` returning real ZODB brains by path
(metadata stays in the ZODB catalog, only indexes move out), `MappingAdapter`,
and convert/rebuild/sync views.

The port stopped at the connector boundary. Indexing was ported; **querying was
not**. Where collective.elasticsearch is a closed loop, this is a write-only
pipeline with the read half unported and unwired.

| Area | c.elasticsearch | plone.typesense (verified) |
|---|---|---|
| Catalog search patches | ✅ | ⚠️ written, not loaded |
| Lifecycle patches (rebuild/clear/uncatalog/move) | ✅ | ⚠️ written, not loaded |
| Event subscribers | ✅ | ❌ stub |
| Delete / unindex | ✅ | ❌ |
| Query assembly | ✅ | ❌ ES DSL, does not import |
| Result / brain mapping | ✅ | ❌ ES response shape |
| Schema from catalog | ✅ | ⚠️ written, does not import |
| Sync / convert views | ✅ | ⚠️ written, not registered |
| REST API | ✅ | ⚠️ written, not registered |
| Engine-only indexes | ✅ | ❌ `ts_only_indexes` empty |
| Binary file indexing | ✅ | ⚠️ delegated to Plone; no fallback |
| Async queue (Redis/RQ) | ✅ | ❌ |
| Upgrade steps | ✅ | ⚠️ not registered |

---

## Where to go next

See **[NEXT-STEPS.md](NEXT-STEPS.md)** for the ordered work plan.
