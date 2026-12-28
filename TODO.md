# TODO

Design intentions for the package. For the current verified state see
[plans/STATUS.md](plans/STATUS.md); for the ordered work plan see
[plans/NEXT-STEPS.md](plans/NEXT-STEPS.md).

- implement renaming and updating of TS collections, use export/import and aliases for this
- to improve updating further, we might need to send new index data to new and old collection for a moment, until we switch the alias
- allow choosing which indexes are indexed in Typesense and which are indexed in Plone's internal catalog
- fields with a read permission are not indexed. They could go to a second collection with its own key, for the users who hold the permission. It must not have a reference to the main collection: a browser can read a joined collection without a key for it.
