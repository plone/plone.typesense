# Adding and updating translations

Each language has a catalog at `<language>/LC_MESSAGES/plone.typesense.po`.
For example, the German catalog is [de/LC_MESSAGES/plone.typesense.po](de/LC_MESSAGES/plone.typesense.po).

Install GNU gettext and put `i18ndude` on your `PATH`. On macOS, use
`brew install gettext`. On Windows, see the [gettext installation guide](https://mlocati.github.io/articles/gettext-iconv-windows.html).

To add a language, run the following from this directory, replacing `fr` with
its language code:

```sh
mkdir -p fr/LC_MESSAGES
msginit --locale=fr --input=plone.typesense.pot --output=fr/LC_MESSAGES/plone.typesense.po
```

Run `./update.sh` from this directory to rebuild the template and synchronize
the catalogs. Then translate the new messages in each `.po` file.
