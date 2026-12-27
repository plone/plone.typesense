"""Time the queries the parity tests use, and write the medians to a JSON file.

    zconsole run <zope.conf> benchmarks/queries.py <site id> <result.json>

Run it on a stock catalog and on one whose indexes Typesense has taken over.  Every query runs
with a warm ZODB cache and with an empty one, and reads the first 20 results as a page would.
"""

from pathlib import Path
from statistics import median
from time import perf_counter

import importlib.util
import json
import logging
import sys

from AccessControl.SecurityManagement import newSecurityManager
from AccessControl.SecurityManagement import noSecurityManager
from Testing.makerequest import makerequest
from zope.component.hooks import setSite
from zope.globalrequest import setRequest

WARM_RUNS = 15
COLD_RUNS = 5
PAGE = 20


def load_queries(site):
    # A stock site without plone.typesense has to run the same queries.
    source = SCRIPT.parents[1] / "src/plone/typesense/tests/catalog_queries.py"
    spec = importlib.util.spec_from_file_location("catalog_queries", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalog = site.portal_catalog._catalog
    brains = sorted((catalog[record] for record in catalog.data), key=lambda b: b.getPath())
    return module.build_queries(brains, "/".join(site.getPhysicalPath()))


def run(catalog, query):
    started = perf_counter()
    result = catalog(**query)
    for brain in result[:PAGE]:
        brain.getPath()
    return (perf_counter() - started) * 1000, len(result)


def repeat(measure, runs):
    """Repeat a measurement, less often when it takes long."""
    results = []
    while len(results) < runs and (len(results) < 3 or sum(t for t, _ in results) < 1000):
        results.append(measure())
    times, counts = zip(*results)
    return median(times), counts[0]


def resident_memory():
    lines = Path("/proc/self/status").read_text().splitlines()
    return next(int(line.split()[1]) for line in lines if line.startswith("VmRSS")) // 1024


def measure(app, site_id):
    app = makerequest(app)
    setRequest(app.REQUEST)
    site = app[site_id]
    setSite(site)
    queries = load_queries(site)
    admin = app.acl_users.getUser("admin").__of__(app.acl_users)
    results = {}
    for user in ("anonymous", "manager"):
        newSecurityManager(None, admin) if user == "manager" else noSecurityManager()
        for name, query in queries.items():
            run(site.portal_catalog, query)
            warm, count = repeat(lambda: run(site.portal_catalog, query), WARM_RUNS)
            results[f"{user}: {name}"] = {"warm": warm, "count": count}
    memory = resident_memory()
    for user in ("anonymous", "manager"):
        newSecurityManager(None, admin) if user == "manager" else noSecurityManager()
        for name, query in queries.items():

            def run_cold():
                app._p_jar.cacheMinimize()
                site.portal_catalog.getId()
                return run(site.portal_catalog, query)

            results[f"{user}: {name}"]["cold"] = repeat(run_cold, COLD_RUNS)[0]
    return {"queries": results, "memory_mb": memory}


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    script, site_id, target = sys.argv[-3:]
    SCRIPT = Path(script).resolve()
    Path(target).write_text(json.dumps(measure(app, site_id), indent=1))  # noqa: F821
