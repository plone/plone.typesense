"""How many HTTP requests one page of search results costs.

Stage 10.4 of ``plans/NEXT-STEPS.md``.  ``TypesenseResult`` caches hits in
buckets of ``bulk_size`` and fetches a bucket at a time, so the interesting
question is not whether paging works -- test_end_to_end_search.py covers that
-- but what it costs.  A result set that quietly issued one request per result
would pass every correctness test in this suite and be unusable on a real
site.

The batching here is ``plone.batching.Batch``, which is what Plone's search
page puts around a catalog result set: it asks for the length once and then
reads the window it is showing.

What the numbers below say:

* Showing the first page costs **one** request.  The search that counts the
  results is the same one that returns the first bucket.
* Showing any later page costs **two**: the count, plus the bucket the page
  falls in.  It is two whether the user is on page 3 or page 300 -- the cost
  does not grow with depth, and the extra request is the price of learning
  ``found`` before knowing which window will be asked for.
* Walking the whole result set costs one request per bucket, and nothing per
  result.
"""

from plone import api
from plone.batching import Batch

from plone.typesense.tests.test_end_to_end_search import TypesenseSearchBase


PREFIX = "plone.typesense.typesense_controlpanel"


class SearchRequestCountBase(TypesenseSearchBase):
    """A site with enough content to fill several buckets."""

    #: Deliberately small, so the test stays fast: the arithmetic that
    #: matters is results-per-bucket, not the absolute numbers.
    BULK_SIZE = 10
    PAGE_SIZE = 5
    TOTAL = 25

    def setUp(self):
        super().setUp()
        api.portal.set_registry_record(f"{PREFIX}.bulk_size", self.BULK_SIZE)
        for i in range(self.TOTAL):
            self.make(f"page-{i:02d}", title=f"Aardvark {i:02d}")
        self.flush()

    def results(self):
        catalog = api.portal.get_tool("portal_catalog")
        return catalog.searchResults(
            SearchableText="Aardvark", sort_on="sortable_title"
        )

    def render(self, batch):
        """Read a batch the way a page template does."""
        return [brain.Title for brain in batch]

    def count_requests(self, func):
        """Search requests issued while ``func`` runs."""
        before = len(self.searches())
        result = func()
        return result, len(self.searches()) - before


class TestOnePageOfResults(SearchRequestCountBase):

    def test_the_first_page_costs_one_request(self):
        (titles, requests) = self.count_requests(
            lambda: self.render(Batch(self.results(), self.PAGE_SIZE, start=0))
        )
        self.assertEqual(
            [f"Aardvark {i:02d}" for i in range(self.PAGE_SIZE)], titles
        )
        self.assertEqual(1, requests)

    def test_a_later_page_costs_two_requests(self):
        """The count, and the bucket the page falls in."""
        start = 10  # page 3 of 5, the start of the second bucket
        (titles, requests) = self.count_requests(
            lambda: self.render(Batch(self.results(), self.PAGE_SIZE, start=start))
        )
        self.assertEqual(
            [f"Aardvark {i:02d}" for i in range(start, start + self.PAGE_SIZE)],
            titles,
        )
        self.assertEqual(2, requests)

    def test_a_page_inside_a_bucket_costs_no_more_than_a_page_at_its_edge(self):
        """A window that straddles nothing must not cost a third request."""
        (_titles, requests) = self.count_requests(
            lambda: self.render(Batch(self.results(), self.PAGE_SIZE, start=15))
        )
        self.assertEqual(2, requests)

    def test_the_deepest_page_costs_the_same_as_the_first_one_past_the_bucket(self):
        """The cost of a page does not grow with how deep it is.

        Pages inside the first bucket are free -- the count fetched it --
        so the comparison has to be between two pages that are both past it.
        """
        (_first, just_past) = self.count_requests(
            lambda: self.render(
                Batch(self.results(), self.PAGE_SIZE, start=self.BULK_SIZE)
            )
        )
        (_second, last_page) = self.count_requests(
            lambda: self.render(
                Batch(self.results(), self.PAGE_SIZE, start=self.TOTAL - self.PAGE_SIZE)
            )
        )
        self.assertEqual(just_past, last_page)

    def test_a_page_inside_the_first_bucket_is_free(self):
        """The count already fetched it, so the window costs nothing more."""
        (_titles, requests) = self.count_requests(
            lambda: self.render(Batch(self.results(), self.PAGE_SIZE, start=5))
        )
        self.assertEqual(1, requests)

    def test_a_page_that_straddles_two_buckets_fetches_both(self):
        """Not a defect, an arithmetic fact worth pinning down.

        A page whose window crosses a bucket boundary needs both buckets, so
        it costs one request more than a page that fits inside one.
        """
        api.portal.set_registry_record(f"{PREFIX}.bulk_size", 4)
        (titles, requests) = self.count_requests(
            lambda: self.render(Batch(self.results(), self.PAGE_SIZE, start=0))
        )
        self.assertEqual(
            [f"Aardvark {i:02d}" for i in range(self.PAGE_SIZE)], titles
        )
        # Bucket 0 comes with the count; results 4 to 7 are a second bucket.
        self.assertEqual(2, requests)


class TestWholeResultSet(SearchRequestCountBase):
    """Scripts and exports walk every result rather than one page."""

    def test_walking_everything_costs_one_request_per_bucket(self):
        expected = -(-self.TOTAL // self.BULK_SIZE)  # ceil
        (titles, requests) = self.count_requests(
            lambda: [brain.Title for brain in self.results()]
        )
        self.assertEqual(self.TOTAL, len(titles))
        self.assertEqual(expected, requests)

    def test_the_request_count_does_not_grow_with_the_result_count(self):
        """The guarantee that matters: no request per result.

        Doubling the bucket size has to halve the requests, which it cannot
        do if anything is fetching per hit.
        """
        (_all, with_small_buckets) = self.count_requests(
            lambda: [brain.Title for brain in self.results()]
        )

        api.portal.set_registry_record(f"{PREFIX}.bulk_size", self.BULK_SIZE * 2)
        (_again, with_big_buckets) = self.count_requests(
            lambda: [brain.Title for brain in self.results()]
        )

        self.assertLess(with_big_buckets, with_small_buckets)

    def test_reading_the_same_page_twice_does_not_search_twice(self):
        """Buckets are cached for the life of the result set."""
        results = self.results()
        self.render(Batch(results, self.PAGE_SIZE, start=10))

        (_titles, requests) = self.count_requests(
            lambda: self.render(Batch(results, self.PAGE_SIZE, start=10))
        )
        self.assertEqual(0, requests)


class TestTheTwoBatchSizesAreIndependent(SearchRequestCountBase):
    """Searching pages on ``bulk_size``; indexing batches on its own setting.

    They shared one record until stage 10.3, so a batch size chosen to make a
    reindex fast decided how many documents every search transferred.
    """

    def test_the_indexing_batch_size_does_not_change_the_search_page(self):
        api.portal.set_registry_record(f"{PREFIX}.index_batch_size", 250)

        results = self.results()
        self.render(Batch(results, self.PAGE_SIZE, start=0))

        self.assertEqual(str(self.BULK_SIZE), self.last_search().get("per_page"))

    def test_the_search_page_size_still_decides_how_much_is_fetched(self):
        api.portal.set_registry_record(f"{PREFIX}.bulk_size", self.TOTAL)
        api.portal.set_registry_record(f"{PREFIX}.index_batch_size", 2)

        (_titles, requests) = self.count_requests(
            lambda: [brain.Title for brain in self.results()]
        )

        self.assertEqual(1, requests, "One page should have held everything.")


class TestCountingIsOneRequest(SearchRequestCountBase):

    def test_asking_only_for_the_length_costs_one_request(self):
        (length, requests) = self.count_requests(lambda: len(self.results()))
        self.assertEqual(self.TOTAL, length)
        self.assertEqual(1, requests)

    def test_the_count_request_carries_the_first_bucket_with_it(self):
        """Why the first page is free: counting already fetched it."""
        results = self.results()
        (_titles, requests) = self.count_requests(
            lambda: self.render(Batch(results, self.PAGE_SIZE, start=0))
        )
        self.assertEqual(0, requests)
