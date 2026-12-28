"""Time what editors do with large files, and write the results to a JSON file.

    zconsole run <zope.conf> benchmarks/files.py <site id> <folder with files> <result.json>

It changes the content, so run it on a copy of the database.  About twenty files are enough.
"""

import json
import logging
import mimetypes
import sys
from pathlib import Path
from shutil import which
from statistics import median

import transaction

from plone import api
from plone.namedfile.file import NamedBlobFile

sys.path.insert(0, str(Path(sys.argv[-4]).resolve().parent))

from editing import Stopwatch, open_site  # noqa: E402


def upload(folder, path):
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    file = NamedBlobFile(path.read_bytes(), content_type, path.name)
    return api.content.create(folder, "File", path.name, title=path.stem, file=file)


def change_title(item):
    item.title = f"{item.title} changed"
    item.reindexObject()


def share(item):
    item.manage_setLocalRoles("AuthenticatedUsers", ["Reader"])
    item.reindexObjectSecurity()


def measure(app, site_id, source):
    site = open_site(app, site_id)
    watch = Stopwatch(app._p_jar.db().storage)
    folder = api.content.create(site, "Folder", "benchmark", title="Benchmark")
    transaction.commit()
    paths = sorted(path for path in Path(source).iterdir() if path.is_file())
    for path in paths:
        watch.time("upload", lambda: upload(folder, path))
    for item in folder.objectValues():
        watch.time("change the title", lambda: change_title(item))
    for item in folder.objectValues():
        watch.time("share", lambda: share(item))
    rename = f"rename a folder with {len(paths)} files"
    for name in ("renamed", "benchmark", "renamed"):
        watch.time(rename, lambda: api.content.rename(folder, name))
    for item in list(folder.objectValues()):
        watch.time("delete", lambda: api.content.delete(item))
    api.content.delete(folder)
    transaction.commit()
    size = median(path.stat().st_size for path in paths)
    return {"files": len(paths), "median size": size, "operations": watch.report()}


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    if which("pdftotext") is None:
        sys.exit("pdftotext is missing, Plone would not read the text of PDF files.")
    site_id, source, target = sys.argv[-3:]
    Path(target).write_text(json.dumps(measure(app, site_id, source), indent=1))  # noqa: F821
