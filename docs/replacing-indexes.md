# Replacing indexes of portal_catalog

Typesense can take over an index of `portal_catalog`. The data of the index then only exists in
Typesense. This page explains how that works, what it brings and where its limits are.

## Which indexes to replace

We recommend `SearchableText`, `Title` and `Description`. They are the largest indexes, and Plone
updates them with every change of a text.

Measured on a university site with 5,339 items, and on the same site with 53,219 items after its
sections were copied. Times are medians in milliseconds, Typesense and Plone ran on one computer.

| | 5,339 items: Plone | 3 indexes | 53,219 items: Plone | 3 indexes |
|---|---:|---:|---:|---:|
| Database, packed | 75 MB | 67 MB | 693 MB | 621 MB |
| Change a text | 35 | 27 | 45 | 25 |
| Written to the database by that | 359 KB | 20 KB | 550 KB | 26 KB |
| Create a page | 50 | 39 | 62 | 43 |
| Publish a page | 13 | 24 | 10 | 26 |
| 4 editors create 60 pages at once | 8.8 s | 6.0 s | 11.0 s | 6.4 s |
| Search page | 45 | 47 | 77 | 67 |
| News listing | 73 | 78 | 107 | 92 |
| Search for one word, index not in memory | 17 | 8 | 47 | 13 |
| Search for one word, index in memory | 0.6 | 4.3 | 3.4 | 7.8 |

- **Saving gets faster**, because Plone no longer rewrites its text indexes. The database grows much
  more slowly between two packs.
- **Searching gets faster on large sites**, and as long as Plone has not loaded its indexes into
  memory. On small sites you will not notice a difference.
- **Publishing gets slower** by 10 to 15 ms, because it waits until Typesense has stored
  the change.
- **Typesense needs** about 5 KB of memory for each item. Filling the collection takes about four
  minutes for 53,219 items.

You can replace more indexes, but that only saves space. With all indexes in Typesense the database
of the large site shrinks to 543 MB, while every page takes 25 to 60 % longer, the sitemap and
renaming a folder three times as long. Plone uses the small indexes for the navigation and for
listings, and in memory they are faster than any request.

### Sites with large files

The gain is much larger if Plone reads the text of PDF files, see [blob-indexing.md](blob-indexing.md).
Measured on the smaller site with 300 more files: 200 German documents with 100 to 400 pages and
100 papers, together 190 MB of text.

| | Plone | 3 indexes |
|---|---:|---:|
| Database, packed | 310 MB | 69 MB |
| Upload a file | 2,674 ms | 529 ms |
| Written to the database by that | 32 MB | 119 KB |
| Change the title of a file | 576 ms | 553 ms |
| Written to the database by that | 25 MB | 37 KB |
| Rename a folder with 20 files | 16.3 s | 5.2 s |
| Delete a file | 1,393 ms | 184 ms |
| Create a page | 65 ms | 41 ms |
| Written to the database by that | 5.3 MB | 140 KB |
| Change the text of a page | 47 ms | 50 ms |
| Search page | 47 ms | 80 ms |
| Live search | 5 ms | 56 ms |
| `@search` | 5 ms | 172 ms |

- **Searches that find many large files are slower.** Typesense loads the complete document of every
  hit, which takes 3 to 4 ms for the text of a large file. `@search` loads 50 hits. Set "Bulk size"
  to 25 in the control panel, that halves its time.
- **Changing a text is slower for Typesense** than adding one. A new title also changes
  `SearchableText`, and Typesense then indexes the text of the whole file again.
- **Typesense needs more memory**, about 1 MB for each of these files.

## How to do it

1. Set up the connection in the control panel and save. This fills the collection.
2. Open `@@typesense-indexes`, select the indexes and choose "Move to Typesense".

"Bring back to the catalog" fills the selected indexes from the content again. The same happens to
all of them when you switch Typesense off in the control panel or uninstall the add-on.

In Python:

```python
from plone.typesense.replacement import replace_indexes, restore_indexes

replace_indexes(["SearchableText", "Title", "Description"])
restore_indexes(["Title"])
```

`replace_indexes` changes nothing and raises an error if Typesense does not have all documents yet.

Pack the database afterwards. Before that, the old data still takes up space.

## How it works

A stand-in takes the place of the index in `portal_catalog`. It keeps the name, the type and the
settings, but stores nothing. Plone looks at the list of indexes before it searches, so deleting an
index would break the search page, collections and `@search`.

- **Typesense answers the query on its own** if it uses a replaced index and Typesense can evaluate
  all of its criteria. Without `sort_on`, the best matches come first.
- **Both answer it together** if only ZCatalog can evaluate a part, for example the position in a
  folder. The stand-in asks Typesense for the matching records, and ZCatalog combines and sorts
  them. This is slower, because it loads the paths of all matching documents: about 0.8 seconds for
  5,000 hits.
- **`portal_catalog` answers the query** if it uses no replaced index.

The results are the same as before, with three exceptions:

- The best matches are ranked by Typesense.
- Results with the same sort value can come in another order.
- A query with nothing but `not` for an index, such as `{"Subject": {"not": "food"}}`, always gives
  the same answer: it leaves out items without any tag, unless the query also searches a text. The
  answer of ZCatalog depends on the index it asks first, and it changes this order after it has
  measured how long each index takes. With a tag that no item has, it leaves out items without any
  tag even if the query searches a text.

## When Typesense does not answer

- Listings and the navigation keep working, as long as they use no replaced index.
- A query for a replaced index finds nothing. It never ignores the criterion, because that could
  show content nobody may see.
- Content can be saved. `portal_catalog` remembers which documents Typesense did not get. Searches
  leave them out until they are sent, with one of the next changes or by `@@typesense-sync`.
- The same happens to a single document that Typesense rejects, or whose values an indexer cannot
  read. It stays hidden until Typesense confirms the complete document, or its removal. The log
  has the reason.
- The first request waits until the client gives up. After that Plone does without Typesense for
  ten seconds before it tries again.

## Limits

- `UID`, `path`, `allowedRolesAndUsers` and `effectiveRange` stay in the catalog. Plone updates the
  permissions below a folder with a search for its path. If Typesense did not answer, that content
  would keep its old permissions. `replace_indexes` only accepts them with `is_experiment=True`.
- The position in a folder is not stored in any index. Plone reads it from the folder.
- Typesense has no transactions. If a request searches after it has changed content, others can
  find that change for a moment, before the request is finished or after it has failed.
- If others change content during a rebuild, only the old collection gets those changes. The new
  one starts without these items, so it never shows an older state of them. The maintenance pages
  send them afterwards. After an upgrade step or a rebuild from Python, run `@@typesense-sync`.
- If Typesense rejects a document during a rebuild, the old collection stays in use. Content that
  an indexer cannot read is left out. The maintenance pages count such items, and the log names
  them. `@typesense-sync` and `@typesense-rebuild` answer with the status `incomplete` and a
  `failed_count` then.
- A range of texts, such as all titles from A to F, has no equivalent in Typesense. The stand-in
  loads all values for it, which takes 7 seconds for 53,219 items. Better keep `sortable_title` in the catalog if you use
  such queries.
- Sorting by more than three indexes is left to ZCatalog.
- Typesense does not get fields with a read permission, see [browser-search.md](browser-search.md).
  An index with the name of such a field cannot move.

## Measuring it yourself

The scripts in `benchmarks/` measure a site with and without replaced indexes:

```sh
zconsole run zope.conf benchmarks/index_sizes.py Plone
zconsole run zope.conf benchmarks/queries.py Plone queries.json
zconsole run zope.conf benchmarks/editing.py Plone editing.json   # changes content, use a copy
zconsole run zope.conf benchmarks/files.py Plone folder/with/files files.json   # the same
python benchmarks/pages.py http://localhost:8080/Plone admin:secret pages.json
```
