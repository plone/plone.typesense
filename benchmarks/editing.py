"""Time what editors do, and write the results to a JSON file.

    zconsole run <zope.conf> benchmarks/editing.py <site id> <result.json>

It changes the content, so run it on a copy of the database.  Every operation commits, and the
growth of the database shows how much of the catalog a change rewrites.
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from time import perf_counter

import json
import logging
import random
import sys

from AccessControl.SecurityManagement import newSecurityManager
from plone import api
from plone.app.textfield.value import RichTextValue
from Testing.makerequest import makerequest
from ZODB.POSException import ConflictError
from zope.component.hooks import setSite
from zope.globalrequest import setRequest

import transaction

PAGES = 40
EDITORS = 4
PAGES_PER_EDITOR = 15


def open_site(app, site_id):
    app = makerequest(app)
    setRequest(app.REQUEST)
    setSite(app[site_id])
    newSecurityManager(None, app.acl_users.getUser("admin").__of__(app.acl_users))
    return app[site_id]


def words_of(site):
    catalog = site.portal_catalog._catalog
    column = catalog.schema["Description"]
    texts = (data[column] for data in catalog.data.values())
    return sorted({word for text in texts for word in (text or "").split() if word.isalpha()})


def text_of(words, length=400):
    return RichTextValue(
        f"<p>{' '.join(random.choices(words, k=length))}</p>", "text/html", "text/x-html-safe"
    )


class Stopwatch:
    def __init__(self, storage):
        self.storage = storage
        self.results = {}

    def time(self, name, change):
        size, started = self.storage.getSize(), perf_counter()
        change()
        transaction.commit()
        elapsed = (perf_counter() - started) * 1000
        self.results.setdefault(name, []).append((elapsed, self.storage.getSize() - size))

    def report(self):
        return {
            name: {"ms": median(ms for ms, _ in runs), "bytes": median(size for _, size in runs)}
            for name, runs in self.results.items()
        }


def edit(site, watch, words):
    folder = api.content.create(site, "Folder", "benchmark", title="Benchmark")
    transaction.commit()
    pages = []

    def create(number):
        title = " ".join(random.choices(words, k=5))
        pages.append(
            api.content.create(
                folder, "News Item", f"page-{number}", title=title, text=text_of(words)
            )
        )

    def change(page):
        page.text = text_of(words)
        page.reindexObject()

    for number in range(PAGES):
        watch.time("create", lambda: create(number))
    for page in pages:
        watch.time("change the text", lambda: change(page))
    for page in pages:
        watch.time("publish", lambda: api.content.transition(page, "publish"))
    for name in ("renamed", "benchmark", "renamed", "benchmark"):
        watch.time(f"rename a folder with {PAGES} pages", lambda: api.content.rename(folder, name))
    for page in pages:
        watch.time("delete", lambda: api.content.delete(page))


def edit_at_once(database, site_id, words):
    """Let several editors save at the same time, and count the retries."""

    def editor(number):
        connection = database.open()
        conflicts = 0
        try:
            site = open_site(connection.root()["Application"], site_id)
            for page in range(PAGES_PER_EDITOR):
                while True:
                    transaction.begin()
                    try:
                        api.content.create(
                            site[f"editor-{number}"],
                            "News Item",
                            f"page-{page}",
                            title=" ".join(random.choices(words, k=5)),
                            text=text_of(words),
                        )
                        transaction.commit()
                        break
                    except ConflictError:
                        transaction.abort()
                        conflicts += 1
        finally:
            transaction.abort()
            connection.close()
        return conflicts

    started = perf_counter()
    with ThreadPoolExecutor(EDITORS) as executor:
        conflicts = sum(executor.map(editor, range(EDITORS)))
    seconds = perf_counter() - started
    return {"pages": EDITORS * PAGES_PER_EDITOR, "seconds": seconds, "conflicts": conflicts}


def measure(app, site_id):
    random.seed(1)
    site = open_site(app, site_id)
    database = app._p_jar.db()
    words = words_of(site)
    watch = Stopwatch(database.storage)
    edit(site, watch, words)
    for number in range(EDITORS):
        api.content.create(site, "Folder", f"editor-{number}", title=f"Editor {number}")
    transaction.commit()
    at_once = edit_at_once(database, site_id, words)
    transaction.begin()
    # The collection in Typesense is not a copy, so nothing may stay there.
    api.content.delete(objects=[site["benchmark"]] + [site[f"editor-{n}"] for n in range(EDITORS)])
    transaction.commit()
    return {"operations": watch.report(), "at once": at_once}


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    site_id, target = sys.argv[-2:]
    Path(target).write_text(json.dumps(measure(app, site_id), indent=1))  # noqa: F821
