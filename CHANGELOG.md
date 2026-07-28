# Changelog

## 1.0.0a1 (unreleased)

- Indexing no longer shares its batch size with searching. The new
  `index_batch_size` control panel setting (default 100) decides how many
  documents go into one bulk import request; `bulk_size` now only decides how
  many results a search fetches at once. Profile version 3 — run the upgrade
  step. Until it runs, indexing falls back to `bulk_size`, so nothing changes
  under an un-migrated site.
- A full reindex streams the objects it walks and releases the ZODB object
  cache between batches, instead of collecting every document id first.
- Initial release.
