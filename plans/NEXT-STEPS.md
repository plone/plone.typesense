# plone.typesense — Next Steps

_Written 2026-07-28 against branch `refac1` @ `9908105`. Stages 0–9 have all
landed. Read **[STATUS.md](STATUS.md)** first for what is actually verified._

## Ground rules

1. **Never mark a step DONE without a test that fails before and passes after.**
   Earlier plan docs claimed completion for work that had been reverted. That
   mistake cost more time than the work itself.
2. **The acceptance gate is the whole suite:**
   ```sh
   .venv/bin/python -m pytest
   ```
   Baseline today: **457 passed, 42 skipped, 0 failed** with no Typesense
   server, and **499 passed, 0 skipped** with one — see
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

Nothing here has ever had load put through it. This is now the last thing
between here and a testable alpha.

| # | Task |
|---|---|
| 10.1 | Reindex a site with 100k objects through `@@typesense-reindex-collection`. Watch memory: `maintenance.index_uids` batches and takes savepoints, but `catalog_uids()` holds every UID at once. |
| 10.2 | Measure a search round trip against the catalog equivalent. The point of the package is that Typesense is faster; prove it. |
| 10.3 | Decide whether `bulk_size` (default 50) is the right batch for import; Typesense takes far larger batches happily. |
| 10.4 | `TypesenseResult` fetches a page per bucket. Check the request count for a paged search in the real Plone search UI. |
| 10.5 | Failover: start two nodes, list the second under `additional_nodes`, stop the first mid-search. (Was 9.4.) |
| 10.6 | Typesense versions other than 0.25.2 — the client warns that some APIs it uses are deprecated on v30+. (Was 9.6.) |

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
