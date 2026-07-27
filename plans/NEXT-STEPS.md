# plone.typesense — Next Steps

_Written 2026-07-27 against branch `refac1` @ `b5d9e26`. The previous version of
this file planned stages 0–8; all of them have landed. Read
**[STATUS.md](STATUS.md)** first for what is actually verified._

## Ground rules

1. **Never mark a step DONE without a test that fails before and passes after.**
   Earlier plan docs claimed completion for work that had been reverted. That
   mistake cost more time than the work itself.
2. **The acceptance gate is the whole suite:**
   ```sh
   .venv/bin/python -m pytest
   ```
   Baseline today: **457 passed, 9 skipped, 0 failed**. The 9 skips are the
   real-server tests.
3. **One concern per commit**, so a revert like `b7ba5f9` can never again take
   out a dozen unrelated fixes at once.

---

## Stage 9 — Run it against a real Typesense server

This is now the only thing between here and a testable alpha, and it is
blocking: everything is verified against a protocol fake, and no line of this
package has ever spoken to a real Typesense instance.

| # | Task |
|---|---|
| 9.1 | Start a server (`./start-typesense.sh`, needs docker or podman) and run `TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest src/plone/typesense/tests/test_real_typesense_search.py -v`. |
| 9.2 | Confirm the shipped `ts_schema` is accepted by `collections.create()`. The fake checks field types, `default_sorting_field` and nested objects; a real server may object to more. |
| 9.3 | Confirm `query_by_weights`, `infix` and the `highlight_*` parameters do what `test_end_to_end_search.py` assumes. |
| 9.4 | Exercise failover: start two nodes, list the second under `additional_nodes`, stop the first mid-search. |
| 9.5 | Widen the real-server suite until it covers the same ground as `test_end_to_end_search.py`: permissions, sorting, pagination, negation, subtree. |

**Acceptance:** the real-server suite passes with no skips, and STATUS.md's
"[What is still unproven](STATUS.md#what-is-still-unproven)" section shrinks to
performance only.

---

## Stage 10 — Scale

Nothing here has ever had load put through it.

| # | Task |
|---|---|
| 10.1 | Reindex a site with 100k objects through `@@typesense-reindex-collection`. Watch memory: `maintenance.index_uids` batches and takes savepoints, but `catalog_uids()` holds every UID at once. |
| 10.2 | Measure a search round trip against the catalog equivalent. The point of the package is that Typesense is faster; prove it. |
| 10.3 | Decide whether `bulk_size` (default 50) is the right batch for import; Typesense takes far larger batches happily. |
| 10.4 | `TypesenseResult` fetches a page per bucket. Check the request count for a paged search in the real Plone search UI. |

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
- `docs/blob-indexing.md` — which host binaries and Python extras make file
  content searchable.
- `TODO.md` — the original design intentions.
- `src/plone/typesense/tests/fake_typesense.py` — the Typesense-protocol fake,
  including its `filter_by` evaluator and schema validator.
- collective.elasticsearch — the reference implementation this is modelled on.
