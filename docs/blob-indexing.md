# Indexing the text inside files


A `File` in Plone is only findable by its title unless something turns the
uploaded bytes into text. There are two ways that happens, and they run in this
order.

## 1. Plone's own extraction, via `portal_transforms`

`plone.app.contenttypes.indexers.SearchableText_file` already runs blob content
through `portal_transforms`, and whatever it produces lands in `SearchableText`
— which `plone.typesense` then sends to Typesense like any other index value.
So for every MIME type `portal_transforms` can convert, file search works with
no extra configuration.

Whether a conversion path exists depends on binaries installed on the **host**,
not on Python packages:

| Content | Needs | Package |
|---|---|---|
| `.txt`, `.html`, `.xml` | nothing | — |
| `.pdf` | `pdftotext` | `poppler-utils` (Debian/Ubuntu), `poppler` (Alpine, Homebrew) |
| `.doc` (legacy Word) | `wvware` | `wv` |
| `.docx`, `.xlsx`, `.pptx` | an office converter | `libreoffice` (headless), or a Tika server |

On Debian/Ubuntu:

```sh
apt-get install -y poppler-utils wv
```

You can check what a running site can convert:

```python
transforms = api.portal.get_tool("portal_transforms")
transforms._findPath("application/pdf", "text/plain")  # None means: no path
```

Plone only registers a converter while it creates a site. If `pdftotext` was installed
later, `portal_transforms` does not have it, and files are found by their title only. Add
it once, and index the existing files again:

```python
transforms.manage_addTransform(
    "pdf_to_text", "Products.PortalTransforms.transforms.pdf_to_text"
)
for brain in api.content.find(portal_type="File"):
    brain.getObject().reindexObject(idxs=["SearchableText"])
```

## 2. The `plone.typesense` fallback

Where `portal_transforms` has no path — a PDF on a host without `pdftotext`, a
`.docx` without an office converter — `plone.typesense` extracts the text
itself in `blob_extraction.py` and appends it to `SearchableText` before the
document is sent to Typesense.

This fallback is opt-in, because it pulls in pure-Python parsers:

```sh
uv add "plone.typesense[blobs]"
```

which installs `pypdf` (PDF) and `python-docx` (`.docx`).

The fallback deliberately skips any field `portal_transforms` can already
handle, so the text is never extracted twice or appended twice.

### Which to choose

`portal_transforms` with the native binaries is faster and handles more
formats, including scanned documents when an OCR transform is configured. The
Python fallback needs no system packages, which makes it the practical option
in a slim container image. Installing both is fine: the fallback only runs
where the transform chain has nothing to offer.

## What is not extracted

- Images — no OCR is attempted.
- Password-protected or corrupt files. The failure is logged and the rest of
  the document is still indexed.
- Files stored outside a `NamedBlobFile` field.
