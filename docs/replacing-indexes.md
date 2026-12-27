# Replacing indexes of portal_catalog

Typesense can take over an index of `portal_catalog`. The data of the index then only exists in
Typesense. This page explains how that works, what it brings and where its limits are.

## Which indexes to replace

We recommend `SearchableText`, `Title` and `Description`. They are the largest indexes, and Plone
updates them with every change of a text.

@@NUMBERS@@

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
  them.
- **`portal_catalog` answers the query** if it uses no replaced index.

The results are the same as before, with two exceptions: the best matches are ranked by Typesense,
and results with the same sort value can come in another order.

## When Typesense does not answer

- Listings and the navigation keep working, as long as they use no replaced index.
- A query for a replaced index finds nothing. It never ignores the criterion, because that could
  show content nobody may see.
- Content can be saved. `portal_catalog` remembers which documents Typesense did not get. Searches
  leave them out until they are sent, with one of the next changes or by `@@typesense-sync`.
- The first request waits until the client gives up. After that Plone does without Typesense for
  ten seconds before it tries again.

## Limits

- `UID`, `path`, `allowedRolesAndUsers` and `effectiveRange` stay in the catalog. Plone updates the
  permissions below a folder with a search for its path. If Typesense did not answer, that content
  would keep its old permissions.
- The position in a folder is not stored in any index. Plone reads it from the folder.
- Typesense has no transactions. If a request searches after it has changed content, others can
  find that change for a moment, before the request is finished or after it has failed.
- If others change content during a rebuild, only the old collection gets those changes. The
  maintenance pages look for them afterwards. After an upgrade step or a rebuild from Python, run
  `@@typesense-sync`.
- A range of texts, such as all titles from A to F, has no equivalent in Typesense. The stand-in
  loads all values for it, which is slow. Better keep `sortable_title` in the catalog if you use
  such queries.
- Sorting by more than three indexes is left to ZCatalog.
- A scoped search key for the browser respects the permissions, but not the publication dates.

## Measuring it yourself

The scripts in `benchmarks/` measure a site with and without replaced indexes:

```sh
zconsole run zope.conf benchmarks/index_sizes.py Plone
zconsole run zope.conf benchmarks/queries.py Plone queries.json
zconsole run zope.conf benchmarks/editing.py Plone editing.json   # changes content, use a copy
python benchmarks/pages.py http://localhost:8080/Plone admin:secret pages.json
```
