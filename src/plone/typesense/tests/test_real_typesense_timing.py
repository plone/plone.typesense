"""What a search and a rebuild cost in time, against a real server.

Stages 10.1 and 10.2 of ``plans/NEXT-STEPS.md``.  Everything else in this
suite measures *correctness*, and ``test_search_request_count.py`` measures
*request counts* -- which says nothing about how long a request takes.  The
premise of this package is that Typesense is cheaper than a ZODB catalog, and
until this module existed that premise had never been put on a clock.

Two things are measured here:

* **10.2 -- one search round trip**, the patched ``searchResults`` (Typesense)
  against ``_old_searchResults`` (the unpatched ZCatalog) over the same corpus
  and the same query.  Both paths are also asserted to return the *same*
  documents, because a timing comparison between two different result sets
  would be meaningless.
* **10.1 -- where a rebuild's time goes.**  ``index_uids`` resolves every
  object with ``uuidToObject``, which is a catalog lookup per object even
  though the walk already holds the brain.  10.1 left that deliberately
  unchanged pending a measurement; this is the measurement.

Run it with a server, and make the corpus as big as you have patience for::

    TYPESENSE_TEST_SERVER=1 TYPESENSE_BENCH_DOCS=2000 \\
        .venv/bin/python -m pytest -s \\
        src/plone/typesense/tests/test_real_typesense_timing.py

``-s`` matters: the numbers are printed, not asserted.  Wall-clock assertions
belong in nobody's test suite -- the only things asserted here are the ones
that stay true on a slow machine.
"""

import os
import statistics
import time

from plone.app.uuid.utils import uuidToObject
from plone.typesense import maintenance
from plone.typesense.queueprocessor import IndexProcessor
from plone.typesense.tests.test_real_typesense_contract import RealTypesenseBase

#: Documents in the corpus.  Small by default so the ordinary real-server run
#: stays quick; raise it to measure something closer to a real site.
CORPUS_SIZE = int(os.environ.get("TYPESENSE_BENCH_DOCS", "100"))

#: How many times each query is timed.  The median of these is the number
#: worth quoting; a single sample measures the machine's mood.
ITERATIONS = int(os.environ.get("TYPESENSE_BENCH_ITERATIONS", "20"))

#: A token in every document, and one in every tenth.  Both are nonsense
#: words: a real word risks ZCTextIndex's stemmer and Typesense's tokenizer
#: disagreeing about what matches, and then the two paths would be answering
#: different questions.
COMMON = "quokka"
RARE = "zyzzyva"


def _stats(samples):
    """min / median / p95 / max of a list of durations, in milliseconds."""
    ordered = sorted(samples)
    last = len(ordered) - 1
    return {
        "n": len(ordered),
        "min": ordered[0] * 1000,
        "median": statistics.median(ordered) * 1000,
        "p95": ordered[min(last, int(round(0.95 * last)))] * 1000,
        "max": ordered[last] * 1000,
    }


def _measure(func, iterations=ITERATIONS):
    """Time ``func`` ``iterations`` times, after one discarded warm-up.

    The warm-up is not politeness: the first call pays for the HTTP
    connection, the client's health check and a cold ZODB cache, none of which
    a site under load pays on every query.
    """
    func()
    samples = []
    for _ in range(iterations):
        start = time.perf_counter()
        func()
        samples.append(time.perf_counter() - start)
    return _stats(samples)


def _rss_mb():
    """Resident set size in MB, or None where /proc is not available.

    A rebuild's memory is the whole point of the streaming work in 10.1: the
    question is not how fast it runs but whether it survives a site that does
    not fit in RAM.
    """
    try:
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def _report(title, rows):
    """Print a measurement table. Visible under ``pytest -s``."""
    print(f"\n{title}")
    print("-" * len(title))
    for label, stats in rows:
        if isinstance(stats, str):
            print(f"  {label:<38} {stats}")
            continue
        print(
            f"  {label:<38} "
            f"median {stats['median']:8.2f} ms   "
            f"min {stats['min']:8.2f}   "
            f"p95 {stats['p95']:8.2f}   "
            f"max {stats['max']:8.2f}   "
            f"(n={stats['n']})"
        )


class RealTimingBase(RealTypesenseBase):
    """A real server, and a corpus big enough for a query to mean something."""

    CORPUS_SIZE = CORPUS_SIZE

    def setUp(self):
        super().setUp()
        self.uids = self.build_corpus(self.CORPUS_SIZE)

    def build_corpus(self, count):
        """``count`` documents, committed in chunks, in catalog and Typesense.

        Content is written the ordinary way, so the commit drains the indexing
        queue into Typesense: what is being timed later is the same pair of
        indexes a real site would have.
        """
        uids = []
        for i in range(count):
            body = COMMON
            if i % 10 == 0:
                body = f"{body} {RARE}"
            doc = self.make(
                f"bench-{i:06d}",
                f"Benchmark document {i:06d}",
                body=f"{body} lorem ipsum dolor sit amet number {i}",
                description=f"Benchmark description {i:06d} {COMMON}",
            )
            uids.append(doc.UID())
            if len(uids) % 200 == 0:
                self.flush()
        self.flush()
        return uids

    def zcatalog_search(self, **query):
        """The unpatched ZCatalog path the patch keeps a reference to."""
        old = getattr(self.catalog, "_old_searchResults", None)
        if old is None:
            self.skipTest(
                "CatalogTool is not patched, so there is no unpatched path "
                "to compare against."
            )
        return old(**query)

    def uids_of(self, results):
        return {brain.UID for brain in results}


class TestSearchRoundTrip(RealTimingBase):
    """10.2 -- one search, Typesense against the catalog it replaces."""

    def test_both_paths_return_the_same_documents(self):
        """Otherwise the timings below compare two different questions.

        This is the only assertion in the module that can fail for a reason
        worth acting on: if Typesense and ZCatalog disagree about what
        ``SearchableText`` matches, the comparison is void and so, probably,
        is the search.
        """
        if "SearchableText" not in self.catalog.indexes():
            self.skipTest(
                "portal_catalog has no SearchableText index; there is nothing "
                "to compare Typesense against."
            )
        for term, expected in ((COMMON, self.CORPUS_SIZE), (RARE, None)):
            with self.subTest(term=term):
                typesense = self.uids_of(
                    self.catalog.searchResults(SearchableText=term)
                )
                zcatalog = self.uids_of(
                    self.zcatalog_search(SearchableText=term)
                )
                self.assertEqual(
                    zcatalog,
                    typesense,
                    f"'{term}': Typesense returned {len(typesense)} documents, "
                    f"portal_catalog {len(zcatalog)}.",
                )
                if expected is not None:
                    self.assertEqual(expected, len(typesense))

    def query_suite(self, engine, search):
        """The same four queries, over whichever ``search`` is given.

        Both engines are asked the identical questions, so the rows line up
        and the only difference between them is who answered.
        """
        return [
            (
                f"{engine}: count of {self.CORPUS_SIZE}",
                lambda: len(search(SearchableText=COMMON)),
            ),
            (
                f"{engine}: first page of 20, sorted",
                lambda: [
                    brain.Title
                    for brain in search(
                        SearchableText=COMMON, sort_on="sortable_title"
                    )[:20]
                ],
            ),
            (
                f"{engine}: read every result",
                lambda: [brain.Title for brain in search(SearchableText=COMMON)],
            ),
            (
                f"{engine}: count of a 1-in-10 term",
                lambda: len(search(SearchableText=RARE)),
            ),
        ]

    def test_the_round_trip_is_measured(self):
        """Print what a search costs, both ways. Asserts only sanity."""

        def bare_round_trip():
            """One request that matches everything and returns one document.

            The floor under every row below it: network, the client's own
            overhead, and Typesense parsing a query.  Whatever a real search
            costs above this is the work, not the wire.
            """
            return self.raw_search(q="*", per_page=1)["found"]

        cases = [("Typesense: bare round trip, 1 document", bare_round_trip)]
        cases += self.query_suite("Typesense", self.catalog.searchResults)
        if "SearchableText" in self.catalog.indexes():
            cases += self.query_suite("portal_catalog", self.zcatalog_search)

        rows = [(label, _measure(func)) for (label, func) in cases]
        if "SearchableText" not in self.catalog.indexes():
            rows.append(
                ("portal_catalog", "no SearchableText index; not comparable")
            )

        _report(f"10.2 -- one search over {self.CORPUS_SIZE} documents", rows)

        # The only thing worth failing on: the search answered at all, and
        # answered with the right number of documents.
        self.assertEqual(
            self.CORPUS_SIZE,
            len(self.catalog.searchResults(SearchableText=COMMON)),
        )


class TestRebuildThroughput(RealTimingBase):
    """10.1 -- a rebuild against a real server, and where its time goes."""

    def test_a_rebuild_indexes_every_catalogued_object(self):
        """The claim 10.1 could not make without a server: it finishes."""
        before = _rss_mb()
        start = time.perf_counter()
        result = maintenance.reindex_site(clear=True)
        elapsed = time.perf_counter() - start
        after = _rss_mb()

        catalogued = result["catalog_count"]
        indexed = result["indexed"]
        per_second = indexed / elapsed if elapsed else float("nan")
        rows = [
            ("objects in portal_catalog", f"{catalogued}"),
            ("documents sent to Typesense", f"{indexed}"),
            ("wall clock", f"{elapsed:.2f} s"),
            ("throughput", f"{per_second:.1f} objects/s"),
            ("batch size", f"{maintenance.get_index_batch_size()}"),
        ]
        if before is not None and after is not None:
            rows += [
                ("resident memory before", f"{before:.1f} MB"),
                ("resident memory after", f"{after:.1f} MB"),
                (
                    "grew by",
                    f"{after - before:+.1f} MB "
                    f"({(after - before) * 1024 / max(indexed, 1):+.1f} kB/object)",
                ),
            ]
        _report(f"10.1 -- rebuilding {catalogued} catalogued objects", rows)

        self.assertEqual(catalogued, indexed)
        self.assertGreaterEqual(indexed, self.CORPUS_SIZE)
        # And the documents are really there, not merely reported as sent.
        self.assertEqual(
            self.CORPUS_SIZE,
            len(self.catalog.searchResults(SearchableText=COMMON)),
        )

    def test_where_a_rebuild_spends_its_time(self):
        """How much of a rebuild is the ``uuidToObject`` lookup per object.

        10.1 left ``IndexProcessor.get_data`` taking a UID rather than the
        brain the walk already has, on the grounds that the saving was
        unmeasured.  This measures it: resolve-only against
        resolve-and-extract, both with a warm ZODB cache, so the difference is
        the lookup and not the disk.
        """
        uids = [
            uid for uid in maintenance.iter_catalog_uids() if uid != "/"
        ]
        processor = IndexProcessor()

        # Warm the cache once, so neither number below is paying for I/O the
        # other one already did.
        for uid in uids:
            uuidToObject(uid, unrestricted=True)

        start = time.perf_counter()
        for uid in uids:
            uuidToObject(uid, unrestricted=True)
        resolve = time.perf_counter() - start

        start = time.perf_counter()
        for uid in uids:
            processor.get_data(uid)
        extract = time.perf_counter() - start

        share = (resolve / extract * 100) if extract else float("nan")
        _report(
            f"10.1 -- extracting {len(uids)} documents",
            [
                ("uuidToObject only", f"{resolve:.2f} s "
                                      f"({resolve / len(uids) * 1000:.3f} ms each)"),
                ("get_data (resolve + every index)",
                 f"{extract:.2f} s "
                 f"({extract / len(uids) * 1000:.3f} ms each)"),
                ("the lookup's share of extraction", f"{share:.1f} %"),
            ],
        )

        self.assertEqual(len(uids), len(set(uids)))
        self.assertGreater(extract, 0)
