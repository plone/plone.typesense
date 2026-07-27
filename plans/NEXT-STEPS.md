# plone.typesense — Next Steps

_Written 2026-07-27 against branch `refac1` @ `9d06213`. Line numbers verified on
that commit — re-check them if you are reading this much later._

Read **[STATUS.md](STATUS.md)** first for what currently works. This file is the
ordered plan to get from there to a testable alpha.

## Ground rules for future sessions

1. **Never mark a step DONE without a test that fails before and passes after.**
   The previous plan docs were deleted because they claimed completion for work
   that had been reverted. That mistake cost more time than the work itself.
2. **The end-to-end suite is the acceptance gate.** Every stage below names the
   test that must go green. Run it with:
   ```sh
   .venv/bin/python -m pytest src/plone/typesense/tests/test_end_to_end_indexing.py -q
   ```
   Baseline today: **7 passed, 6 failed, 2 skipped**.
3. **Get a real Typesense server as early as you can.** The fake in
   `tests/fake_typesense.py` proves what Plone *sends*; it cannot prove Typesense
   *accepts* it. See [Stage 6](#stage-6--validate-against-a-real-server).
4. **One concern per commit**, so a revert like `b7ba5f9` can never again take out
   a dozen unrelated fixes at once.

---

## Stage 0 — Make the package installable and testable

Nothing else can be verified until these two are fixed.

| # | Task | Where |
|---|---|---|
| 0.1 | Delete `src/plone/__init__.py`. Its `pkg_resources.declare_namespace` makes `plone.typesense` unimportable after `uv pip install -e .` (PEP 420 implicit namespace is correct for a `plone.*` package on Plone 6). Commit `9bffbe6` already removed this once; it came back in a rebase. | `src/plone/__init__.py` |
| 0.2 | Fix the test fixture names: `tests/conftest.py` imports `FUNCTIONAL_TESTING` / `INTEGRATION_TESTING`, `testing.py` defines `PLONE_TYPESENSE_*`. Pick one set of names and use it in both. | `tests/conftest.py`, `src/plone/typesense/testing.py` |

**Acceptance:** `uv pip install -e .` then `python -c "import plone.typesense"`
succeeds with no symlink hacks, and `pytest tests/` collects.

---

## Stage 1 — The one-line fix with the biggest blast radius

| # | Task | Where |
|---|---|---|
| 1.1 | Add `prefix="plone.typesense.typesense_controlpanel"` to the `registry.forInterface(...)` call. Without it every setting reads as `None`. | `utils.py:15` |
| 1.2 | Make `get_ts_only_indexes()` return a consistent type. It returns a `set` on the happy path and a `list` on the `AttributeError` fallback; `all_attributes` then calls `.union()` on it and raises. | `utils.py:21-29` |

**Acceptance:** `TestTypesenseOnlyIndexes` (2 tests) and
`TestSearchableTextIndexRemoval::test_searchable_text_still_reaches_typesense_without_catalog_index`
go green — 3 of the 6 failures.

This is the single highest-value change in the whole plan: it restores
Typesense-only indexes, which is the feature the package exists for
(see `specs/indexing-strategies.md`).

---

## Stage 2 — Close the write path

| # | Task | Where |
|---|---|---|
| 2.1 | Implement `unindex()` — queue the UUID into `actions.unindex` instead of printing. | `queueprocessor.py:227-231` |
| 2.2 | Add the `delete` branch to `commit_ts()`; it currently handles only `index` and `update`, so queued deletes are dropped. `IndexingActions.all()` already emits `("delete", uuid, data)`. | `queueprocessor.py:242-264` |
| 2.3 | Fix `delete()`: `{"filter_by=id": uids}` is a dict *key* of `"filter_by=id"`. Should be `{"filter_by": "id:[uid1,uid2]"}`. | `global_utilities/typesense.py:198-207` |
| 2.4 | Replace the event-handler stub with a real handler that routes to the IndexProcessor, and register the missing lifecycle subscribers (removed, moved/renamed, copied, workflow transition). | `subscribers/index_in_typesense.py`, `subscribers/configure.zcml` |
| 2.5 | Make `TypesenseError` inherit `Exception`, not `BaseException` — right now `except Exception` cannot catch it. | `global_utilities/typesense.py:10` |
| 2.6 | Remove `print()` / `pprint()` of full index payloads from the indexing hot path; use `log.debug`. | `queueprocessor.py:52,58,98,142,224,231,235,239,250-259,277` |

**Acceptance:** `TestContentIsIndexed::test_deleting_content_removes_the_typesense_document`
goes green — 4 of 6 failures fixed. No stdout noise during a test run.

---

## Stage 3 — Wire up what is already written

Four complete modules are dead code purely because they are not registered.

| # | Task | Where |
|---|---|---|
| 3.1 | Add the missing interfaces so the dead modules can import: `IQueryAssembler`, `IMappingAdapter`, `IMappingProvider`, `IReindexActive`. | `interfaces.py` |
| 3.2 | Fix `query.py`'s import: it asks for `getIndex`, the function is `get_index`. | `query.py:2,47` |
| 3.3 | Add `active` to `TypesenseManager` (or change callers to `enabled`), and define `raise_search_exception` as a registry-backed property. Both are referenced and neither exists. | `manager.py:80,108`, `patches/__init__.py:28,52,190` |
| 3.4 | Add `<include package=".patches" />` and `<include package=".services" />` to the package's `configure.zcml`. | `configure.zcml:46-52` |
| 3.5 | Register the views that exist but are unreachable: `typesense-sync`, `typesense-convert`, `typesense-scoped-search-key`, and `browser/search.py`. README.md documents all of these URLs and they currently 404. | `views/configure.zcml`, `browser/configure.zcml` |
| 3.6 | Register the GenericSetup upgrade steps and reconcile the profile version — `metadata.xml` says `1000`, `upgrades.upgrade_to_2` implies `2`. | `configure.zcml`, `profiles/default/metadata.xml` |
| 3.7 | Fill in the `post_install` / `uninstall` handlers (currently empty stubs) — at minimum create the collection on install and offer to drop it on uninstall. | `setuphandlers.py:19-26` |

**Acceptance:** `TestSearchRouting::test_catalog_tool_search_methods_are_patched`
goes green — 5 of 6. All of `views/` is reachable over HTTP.

Do **not** expect search to work yet — that is Stage 4.

---

## Stage 4 — Port the read path from Elasticsearch to Typesense

This is the real work: **days, not hours**. Everything above is plumbing; this is
a genuine translation. Nothing here is a bug fix — the code is correct
Elasticsearch and simply targets the wrong engine.

| # | Task | Where |
|---|---|---|
| 4.1 | Rewrite `BaseIndex.get_query()` and every subclass to emit Typesense `filter_by` strings instead of ES query DSL (`match_phrase`, `range`, `bool/should`, `match_all`). Reuse the already-written and already-tested `TypesenseFilterBuilder` — do not hand-concatenate strings. | `indexes.py` (all `get_query`), `filters.py` |
| 4.2 | Rewrite `QueryAssembler.__call__` and `normalize()` to produce a Typesense search payload (`q`, `query_by`, `filter_by`, `sort_by`, `per_page`, `page`) instead of an ES body. `normalize()` currently emits ES sort syntax (`[{field: {order: asc}}, "_score"]`). | `query.py` |
| 4.3 | Rewrite `TypesenseResult` for the Typesense response shape: `{"hits": [...], "found": N}`, not `["hits"]["hits"]` / `["total"]["value"]`. | `result.py:111-113,157-159` |
| 4.4 | Add the `_search()` method `TypesenseResult` calls but `TypesenseManager` never defines — pagination via `page`/`per_page`, honouring `bulk_size`. | `manager.py`, `result.py:111,157` |
| 4.5 | Fix `TypesenseResult.__getitem__` slicing: `range(key.start, key.end)` — slices have `.stop`. Also handle `None` start/stop. | `result.py:139` |
| 4.6 | Fix `BrainFactory`: it reads `result["fields"]["path.path"]` (ES) and assigns `brain["Description"]` (brains are not item-assignable). Also define `highlight_threshold` on the manager, or drop the reference. | `result.py:71-87` |
| 4.7 | Delete `TypesenseManager.get_record_by_path()` — it is dead ES code referencing `self.connection` and `self.index_name`, neither of which exists. | `manager.py:36-41` |
| 4.8 | Verify permission filtering end to end: `allowedRolesAndUsers` is indexed, but confirm it is actually applied as a `filter_by` on every restricted search, and that the catalog fallback is *restricted* when `check_perms=True`. | `manager.py:77-111` |

**Acceptance:** `TestSearchRouting::test_catalog_search_queries_typesense` goes
green — the full end-to-end suite passes. Add tests for: a permission-filtered
search returning fewer results for anonymous than for a Manager; sorting;
pagination past the first bulk; and a negation query.

---

## Stage 5 — Binary content (PDF / office)

Plone already extracts blob text in
`plone.app.contenttypes.indexers.SearchableText_file` via `portal_transforms`,
and that text already flows to Typesense — verified with a `text/plain` file. The
gap is only the transform toolchain and the missing fallback.

| # | Task | Where |
|---|---|---|
| 5.1 | Document the OS requirement for full-text file search: `poppler-utils` (`pdftotext`) for PDF, and an office converter (LibreOffice/Tika) for `.docx`. Without them, `.doc` and HTML work and PDF/`.docx` yield nothing. | `README.md`, `docs/` |
| 5.2 | Wire `blob_extraction.py` in as a fallback — it is complete and has never been called. Call it from `queueprocessor.get_data_for_ts()` when `portal_transforms` returns nothing, and merge the result into `SearchableText`. | `queueprocessor.py:90-143`, `blob_extraction.py` |
| 5.3 | Declare the fallback dependencies (`pypdf`, `python-docx`) as an extra, e.g. `[project.optional-dependencies] blobs = [...]`. Today `blob_extraction.py` imports them defensively but nothing installs them, so the fallback is inert. | `pyproject.toml:28-38` |
| 5.4 | Decide the fate of `queueprocessor.get_blob_data()`. It collects `{path, filename}` into `actions.index_blobs`, which `commit_ts()` never sends. Either send it or delete it. | `queueprocessor.py:279-292` |

**Acceptance:** `TestBinaryContentExtraction::test_pdf_text_content_reaches_typesense`
and `…docx…` stop skipping and pass. They currently self-skip when no transform
path exists, so they will start running as soon as the toolchain is present.

---

## Stage 6 — Validate against a real server

Everything above is verified against a protocol fake. These three questions can
only be answered by a real Typesense instance, and any of them could reject
collection creation or the first upsert with a 400:

| # | Question | Where |
|---|---|---|
| 6.1 | `default_sorting_field` is set to `"sortable_title"`, a **string**. Typesense may require a numeric field (`int32`/`int64`/`float`) there. | `controlpanels/typesense_controlpanel/controlpanel.py` (`ts_schema` default) |
| 6.2 | `effectiveRange` is sent as a **nested object** (`{effectiveRange1, effectiveRange2}`) but the schema does not set `enable_nested_fields`. | same, plus `queueprocessor.get_data_for_ts` |
| 6.3 | `getObjPositionInParent` is sent as an **int** against a `"type": "string"` declaration. Also check `cmf_uid`, which alternates between `""` and an int. | same |

Also in this stage:

| # | Task | Where |
|---|---|---|
| 6.4 | Pin the `typesense` dependency. It is unpinned and resolves to 2.0.0, where `typesense.RequestUnauthorized` and `typesense.TypesenseClientError` no longer exist — `test_connection()` raises `AttributeError` instead of reporting a bad key. | `pyproject.toml:31`, `global_utilities/typesense.py:121-124` |
| 6.5 | Reconsider passing `json.dumps(obj)` to `documents.upsert()` / `.update()`. The client expects a mapping; it currently works only because the string is passed through as the request body. It is fragile across client versions. | `global_utilities/typesense.py:169,178` |
| 6.6 | Re-enable bulk import. `index()` upserts one document per HTTP request in a loop; the batched `documents.import_()` path is commented out. This matters for any real reindex. | `global_utilities/typesense.py:171-196` |
| 6.7 | Consider trimming `object_provides` before indexing — every document currently ships ~35 dotted interface names. | `queueprocessor.get_data_for_ts` |

---

## Stage 7 — Fix the maintenance views

The reindex view is the only registered view and it cannot work.

| # | Task | Where |
|---|---|---|
| 7.1 | `ts_connector.index(self.objects)` passes Plone content objects where the connector does `json.dumps()` on each — it needs the extracted dicts from the IndexProcessor. | `views/typesense_reindex_collection.py:29-37` |
| 7.2 | The `if len(self.objects) > 0` branch sits *inside* the per-object callback, so the buffer is re-indexed after every single object. Move it after the walk. | same, lines 33-37 |
| 7.3 | `return self.index()` — `BrowserView` has no `index` unless the template is bound; verify or return the template explicitly. | same, line 39 |
| 7.4 | Change the permission from `zope2.View` to a manage permission — any anonymous visitor can currently trigger a full site reindex. Add CSRF protection. | `views/configure.zcml:14` |
| 7.5 | Once registered (3.5), give `typesense-sync` a real UID-diff implementation: reindex documents present in Plone but missing in Typesense, delete orphans. This is the production drift-detection tool. | `views/typesense_sync.py` |

---

## Stage 8 — Triage the existing test suite

**247 failed, 169 passed**, 5 modules that cannot be collected. Do this *last* —
most failures are testing behaviour that `b7ba5f9` reverted, so they will resolve
or become obviously obsolete as Stages 1–4 land.

1. Fix the 5 collection errors first (`test_facets`, `test_query_assembler_registration`,
   `test_query_assembly_filters`, `test_real_typesense_search`,
   `test_view_typesense_test_connection`) — they import names that do not exist,
   including a `views/typesense_test_connection` module that was never written.
2. Then split the remainder into: (a) tests for behaviour that should exist and is
   now implemented — keep and fix; (b) tests for reverted behaviour that is not
   coming back — **delete them**, do not fix them.
3. Only then chase a green baseline.

---

## Deferred backlog

Real ideas, none of them blocking an alpha. Kept here so they are not lost.

- **Async indexing queue** (Redis/RQ, two priorities, retry) so large edits do not
  block the request. collective.elasticsearch has this; it matters at scale.
- **Collection rename / zero-downtime schema migration** using export/import plus
  alias switching — dual-write to old and new collections during the switch.
  (The alias machinery in `_get_next_aliased_collection_name` is the start of this.)
- **Field-level read permissions** — exclude fields with field-level permissions
  from the main collection; serve them from a separate collection or fetch later.
- **Scoped search keys** so a browser client can query Typesense directly with the
  user's own permission filter baked into the token. `scoped_search.py` is written;
  it needs its view registered (3.5) and a real integration test.
- **Synonyms** — `synonyms.py` is written and never called; needs a control-panel
  field and a sync hook.
- **Faceted search API** — fields are already marked `facet: true`; no aggregation
  API is exposed.
- **Semantic / vector search** via Typesense embeddings.
- **Query result caching** with a configurable TTL.

---

## Reference

- `specs/indexing-strategies.md` — the design intent for Typesense-only vs
  catalog indexes. Still accurate; Stage 1 is what makes it real.
- `TODO.md` — the original design intentions, still valid.
- `src/plone/typesense/tests/fake_typesense.py` — the Typesense-protocol fake.
- collective.elasticsearch — the reference implementation this is modelled on.
