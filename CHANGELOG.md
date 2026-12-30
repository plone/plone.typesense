# Changelog

## 1.0.0a1 (unreleased)

- **Breaking change, profile 5:** provision per-site credentials outside Plone before upgrading.
  The upgrade removes old keys and connection records. Revoke old keys and rebuild each site.
  Neither the registry nor global environment keys control the destination any more.
- Ship the optional `plone-typesense install-server` and `provision` commands with the wheel.
  Separate data, alias and opt-in browser keys. Check numbered targets before using them and
  keep pending index changes separate when a transaction spans multiple sites.

- Return the same results as `portal_catalog`. Before, a search could miss content, find too much
  or ignore a criterion: tokenized filters let the user `jdoe` see what only `j.doe` may see, and
  comments, content without a date and dates in lists were not indexed at all.
- Typesense can take over indexes of `portal_catalog`. A stand-in without data keeps the name, so
  Plone, `plone.api` and `plone.restapi` still find the index. Choose the indexes on the new page
  `@@typesense-indexes`. Deleting indexes from the catalog is not needed any more, the upgrade
  step brings them back as stand-ins.
- Profile version 4 — run the upgrade step. It builds a new collection, because the filters need
  fields that existing documents do not have.
- Follow transactions: a search finds the changes of its own transaction, and an aborted
  transaction or savepoint leaves no traces in Typesense.
- Changes are sent before the commit instead of during it, when ZODB can hold its lock. Changes
  that Typesense did not get are remembered and sent with one of the next changes.
- Hide a document until Typesense has confirmed its current state. Before, a retracted item could
  still be found after Typesense had rejected the change, had left it out of its answer, or after
  an indexer had failed. An outage while a loop changes its own search results does not keep the
  content from being saved any more.
- Do without Typesense for ten seconds after it did not answer, instead of waiting for it in every
  search of a page.
- A rebuild fills a new collection beside the old one, and replaces it only if nothing failed.
- `@@typesense-sync` also finds outdated documents, including a second edit within one minute and
  changed publication dates. Items that it cannot repair stay hidden and are reported.
- A rebuild does not bring back permissions that somebody has changed while it was running, and it
  does not replace the old collection if Typesense rejects a document.
- Changes that do not use the indexing queue reach Typesense, such as a reindex of single indexes
  in the ZMI.
- Saving a changed schema rebuilds the collection. Before, it left an empty one.
  The button "clear and rebuild" works.
- `@@typesense-search` only shows what the user may see. It takes nothing but indexes, sorting and
  batching from the browser. Before, everybody could find expired content with `show_inactive`.
- A query with nothing but `not`, such as `{"Subject": {"not": "food"}}`, does not find items
  without any value any more, as in `portal_catalog`. Together with a text it still does.
- `replace_indexes` refuses the indexes that protect content, also in Python code.
- With a key from `@@typesense-scoped-search-key` a browser only finds what its user finds in Plone.
  The key now respects publication dates, expires after 15 minutes, works for one collection only
  and must not be cached. Hits have the metadata columns of `portal_catalog`. Before, every hit had
  its full text, 1 MB for a large PDF file.
- Typesense does not get fields with a read permission any more, neither on their own nor in
  `SearchableText`. A browser could guess them with filters. The hits name these fields in
  `private_fields`, and the new endpoint `@private-fields` returns the values the user may read.
- If a private value cannot be removed from an item, no index gets anything but the metadata of
  Plone. This covers values like `0`, and behaviors that no form shows. An indexer that is allowed
  to read a private field does not share it with the other indexers of the same index.
- If more users find an item than may view it, Typesense only gets its metadata, but neither the
  text of its body and files nor the fields that require "View".
- Refuse fields with a read permission that have an index or a metadata column in `portal_catalog`,
  that are searchable, or that an indexer reads. The import of a profile and the rebuild fail, and
  the start of Zope logs an error. Remove such indexes and columns before you update, and mark
  indexers whose result gives nothing private away with `allow_private_fields`. Every rebuild
  checks this now, also "Clear and Rebuild" of `portal_catalog` and the upgrade step.
- Browsers get no keys after a field has become private, or after an update from an older version,
  until the collection has been rebuilt.
- Ask for all criteria of a query in one request, and count the values of an index in memory.
- Find phrases in long files. Typesense forgets the positions of all words after the first 65,535,
  so `SearchableText` is sent in parts now. The upgrade step to version 4 includes this change.
- Split large import requests. The text of 100 PDF files in one request could take longer than the
  timeout.
- Add a German translation. Errors about private fields, rejected or missing documents are
  translated as well.
- Indexing no longer shares its batch size with searching. The new
  `index_batch_size` control panel setting (default 100) decides how many
  documents go into one bulk import request; `bulk_size` now only decides how
  many results a search fetches at once. Profile version 3 — run the upgrade
  step. Until it runs, indexing falls back to `bulk_size`, so nothing changes
  under an un-migrated site.
- A full reindex streams the objects it walks and releases the ZODB object
  cache between batches, instead of collecting every document id first.
- The pages for indexes, synchronization, conversion and reindexing link back to the control panel.
- Drop the unused dependency on `z3c.jbot`.
- Initial release by MrTango.
