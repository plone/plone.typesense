# Searching Typesense from the browser

A browser can search Typesense directly, without waiting for Plone. It needs a key from Plone. With
this key each user can only find items that a search in Plone shows them as well.

## Setup

1. Create a key that can only search. Typesense refuses keys for users that are made from an admin
   key.

   ```sh
   curl https://search.example.com/keys -H "X-TYPESENSE-API-KEY: $ADMIN_KEY" -d '{
     "description": "Search from the browser",
     "actions": ["documents:search"],
     "collections": ["content", "content-.*"]
   }'
   ```

   Replace `content` with the name of your collection.
2. Enter it as "Typesense search-only API key" in the control panel.
3. Browsers have to reach Typesense, with HTTPS if the site uses it. Start it with
   `--enable-cors=true --cors-domains=https://www.example.com`, the addresses of your site. The admin
   key must stay in Plone.

## Searching

```js
const { key, collection } = await (
  await fetch(`${portalUrl}/@@typesense-scoped-search-key`)
).json();
const query = new URLSearchParams({ q: "informatik", query_by: "Title,SearchableText" });
const { hits } = await (
  await fetch(`https://search.example.com/collections/${collection}/documents/search?${query}`, {
    headers: { "X-TYPESENSE-API-KEY": key },
  })
).json();
```

Get a new key before `expires_at`, and after the user has logged in or out.

Typesense also finds words with typos. For the same matches as in Plone, set `prefix=false`,
`num_typos=0` and `drop_tokens_threshold=0`.

## What the key allows

Plone writes these parameters into the key and signs it. Typesense applies them to every search,
whatever else the browser asks for.

- **Items:** the roles, groups and local roles from `allowedRolesAndUsers`, and the publication
  dates unless the user may see inactive content. This is the filter of
  `portal_catalog.searchResults`. Like there, "Access contents information" decides, not "View".
  See [below](#items-that-only-some-may-view) for items where this makes a difference.
- **Fields of the hits:** the metadata columns of `portal_catalog`, as far as the collection has
  such a field. The full text is not one of them.
- **Text snippets:** as set for highlighting in the control panel, none by default.
- **15 minutes:** a user who leaves a group can use the old key that long, and content that expires
  stays visible that long. Changed permissions of an item count as soon as Typesense has stored
  them. If it rejects the change or does not answer, Plone and new keys hide the item right away,
  but a key that somebody already has still finds the old document until it expires.

Leave the search-only API key empty if this delay is not acceptable, for example on a site with
confidential content. Then no browser gets a key, and all searches go through Plone.

A user can find out whether another user or group, whose id they know, may see an item that they
see themselves. They cannot list these users and groups.

## Items that only some may view

"Access contents information" lets a user find an item, and "View" lets them read its content. The
workflows of Plone grant both to the same users. If your workflow or a local role lets more users
find an item than view it, Typesense only gets the metadata of this item:

- `SearchableText` has the id, title, description and tags, but not the body or the text of files.
  Snippets cannot show more than that.
- Other text indexes and fields with the read permission `zope2.View` are missing.
- Nobody finds the item by its content in Typesense, not even users who may view it.

A changed permission has this effect right away, no matter whether anything else has changed.

Indexes that you add yourself count as metadata, except for text indexes: `portal_catalog` answers
everybody who finds the item as well.

## Fields with a read permission

The key limits which items a user finds. It cannot limit which fields a search uses: with
`filter_by=salary:9*` a browser could guess a value digit by digit, even if no hit shows it. A join
with a second collection has the same problem.

Typesense therefore does not get fields with their own read permission, such as

```python
directives.read_permission(salary="cmf.ReviewPortalContent")
```

- The value is also missing in `SearchableText` and all other indexes. The indexers read a copy of
  the item without it, so this includes your own indexers.
- If `SearchableText` has moved to Typesense, nobody finds an item by the text in such a field any
  more.
- If a behavior keeps the value in a storage of its own, it cannot be removed from the copy.
  Typesense then only gets the metadata that Plone itself provides: dates, permissions, title,
  description, tags and the like. Your own indexes stay empty for that item, and the log has a
  warning. Attributes and annotations are no problem.
- This includes behaviors that no form shows, because they are no `IFormFieldProvider`.
- `zope.Public` does not count as a read permission here, and `zope2.View` only for
  [items that not everybody may view](#items-that-only-some-may-view).

### When a public field becomes private

Typesense, `portal_catalog` and keys that browsers already have still know the old values. Plone
notices the new read permission and gives browsers no more keys (`503`) until a rebuild has
succeeded. A rebuild that fails changes nothing about that. The same applies to a collection that
an older version of this package has built.

1. Delete the search-only key in Typesense if nobody may use an old key for up to 15 minutes. This
   locks out all browsers at once.

   ```sh
   curl https://search.example.com/keys/$KEY_ID -X DELETE -H "X-TYPESENSE-API-KEY: $ADMIN_KEY"
   ```

2. Install the new schema, together with an upgrade step that removes the index, the metadata
   column and the searchable mark of the field. The import fails if something is left.
3. Run "Clear and Rebuild" of `portal_catalog` in the Management Interface. It removes the old
   values from the full text and from the metadata, and also fills a new collection in Typesense.
   The old collection is deleted.
4. Search for an old value in Plone. If nothing is found, create a new search-only key and enter it
   in the control panel.

Until step 3 is done, a search in Plone can still find the item by the old value, as in any Plone
site. Close the site for visitors if that is not acceptable. Backups and snapshots of Typesense
also keep the old values.

A collection of an older version can also have the text of items that not everybody may view.
Steps 1, 3 and 4 remove that as well.

### Keep them out of portal_catalog

The catalog of Plone does not check the read permission of a field either. `@search` shows a
metadata column to everybody who finds the item, and an index lets everybody guess the value. So
this package refuses private fields

- that have an index or a metadata column,
- that are marked as searchable while their type has the behavior `plone.textindexer`,
- that an indexer reads for another index or column, or for `SearchableText`.

```
ExposedPrivateFields: portal_catalog must not have private fields. It does not check their read
permission, so everybody who finds an item could read or guess them:
- 'salary' of the content type 'person' (cmf.ReviewPortalContent): remove the index 'salary',
  do not read it in my.addon.indexers.income for 'income'
```

| When | What happens |
|---|---|
| A profile of any package is imported, also by an upgrade step | The import fails, and Plone keeps nothing of it. |
| The collection or `portal_catalog` is rebuilt, by hand, by Python code or by an upgrade step | The rebuild fails before it changes anything, and the old collection stays in use. |
| Zope starts | The log has an error for each site. Zope starts anyway, because you need the site to remove the index. |

The check looks at the content types and the catalog of the site as a whole, so it does not matter
which package added which part. To find the mistake even earlier, call it in the tests of your
package after its profile is installed:

```python
from plone.typesense.exposed_fields import check_private_fields

def test_private_fields_stay_private(self):
    check_private_fields()
```

- An index belongs to all content types. If another type has a public field with the same name,
  rename one of them.
- For indexers, the check reads the code of the function, class or method that Plone uses for the
  content type. It follows functions and classes of the same package, also in the form
  `helpers.read_salary(obj)`. It cannot see what other packages read, what a function imports
  itself, methods of other objects, names that are put together at runtime, and code that goes
  through all fields of a schema. One example is `image_scales` of Plone, which also describes the
  images of private fields.
- The check is only a warning for developers. What Typesense gets does not depend on it, because
  the indexers never see the values.
- It does not run when somebody adds an index in the Management Interface. The next start of Zope
  reports it.

### Indexers that may read a private field

Sometimes the result of an indexer gives nothing private away. Then declare which fields it reads:

```python
from plone.indexer import indexer
from plone.typesense.indexer_code import allow_private_fields

@indexer(IPerson)
@allow_private_fields("salary")
def has_salary(obj):
    return bool(obj.salary)
```

The check still refuses all other private fields in this indexer. Typesense gets the same result as
`portal_catalog`. Without the declaration, an indexer that runs for Typesense never sees the value.
This is also true if an index reads several indexers: each one only sees what it has declared.

### Showing them

A hit names the private fields of its content type in `private_fields`, whether they have a value or
not. The browser can ask Plone for the values of a whole page of hits:

```js
const uids = hits.map((hit) => hit.document)
  .filter((item) => item.private_fields)
  .map((item) => ["UID:list", item.UID]);
if (uids.length) {
  const { items } = await (
    await fetch(`${portalUrl}/@private-fields?${new URLSearchParams(uids)}`, {
      headers: { Accept: "application/json" },
    })
  ).json();
}
```

```json
{
  "items": [
    {
      "@id": "https://www.example.com/jane",
      "UID": "5f2c…",
      "private_fields": ["grade", "salary"],
      "salary": "93500"
    }
  ]
}
```

Plone checks the read permission of each field for each item. Here the user may read `salary`, but
not `grade`. Items that the user may not see are missing. Send the login of the user along, as for
every request to plone.restapi.
