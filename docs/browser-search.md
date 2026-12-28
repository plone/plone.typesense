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
- **Fields of the hits:** the metadata columns of `portal_catalog`, as far as the collection has
  such a field. The full text is not one of them.
- **Text snippets:** as set for highlighting in the control panel, none by default.
- **15 minutes:** a user who leaves a group can use the old key that long, and content that expires
  stays visible that long. Changed permissions of an item count immediately.

A user can find out whether another user or group, whose id they know, may see an item that they
see themselves. They cannot list these users and groups.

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
- An index with the name of the field stays in `portal_catalog`. Plone still answers queries for
  it, also together with a text search. Better do without such an index: the catalog of Plone does
  not check the read permission, so anybody can guess the value with `@search`. The same goes for
  private fields in `SearchableText`, and a metadata column shows the value to everybody who finds
  the item.
- If `SearchableText` has moved to Typesense, nobody finds an item by the text in such a field any
  more.
- If a behavior keeps the value in a storage of its own, Typesense does not get any text of that
  item. Attributes and annotations are no problem.
- `zope2.View` and `zope.Public` do not count as a read permission here.

Rebuild the collection after you add a read permission to a field. Before that, Typesense still has
the old values.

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
