"""Failover across ``additional_nodes``: what happens when a node goes away.

Stage 10.5 of ``plans/NEXT-STEPS.md``.  The connector hands ``nodes``,
``num_retries`` and ``healthcheck_interval_seconds`` to the Typesense client,
and until now nothing exercised them: the settings were verified to *reach* the
client, never to *do* anything.  ``test_connection_resilience.py`` still covers
that half; this covers the behaviour.

Two Typesense-protocol fakes share one collection store -- which is what a two
node cluster looks like from the client's side -- and one of them is stopped
mid-flight.

The client picks nodes round-robin, so which node serves a given request is
incidental.  What the tests below pin down is not incidental: with the primary
gone, the request still succeeds, it succeeds on the other node, and a node
already known to be down is not tried again.
"""

import time
import unittest

import transaction
from plone import api
from plone.app.testing import TEST_USER_ID
from plone.app.testing import setRoles
from zope.component import getUtility

from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.tests.fake_typesense import FakeTypesenseServer


PREFIX = "plone.typesense.typesense_controlpanel"


class FailoverBase(unittest.TestCase):
    """A Plone site pointed at a two node cluster of protocol fakes."""

    layer = PLONE_TYPESENSE_FUNCTIONAL_TESTING

    #: Long enough that a node marked unhealthy stays out for the whole test.
    healthcheck_interval = 300
    num_retries = 3

    @classmethod
    def setUpClass(cls):
        cls.node_a = FakeTypesenseServer().start()
        cls.node_b = FakeTypesenseServer().start().mirror(cls.node_a)

    @classmethod
    def tearDownClass(cls):
        cls.node_a.stop()
        cls.node_b.stop()

    def setUp(self):
        self.portal = self.layer["portal"]
        self.request = self.layer["request"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])

        for node in (self.node_a, self.node_b):
            if not node.running:
                node.start()
            node.reset()

        api.portal.set_registry_record(f"{PREFIX}.host", "127.0.0.1")
        api.portal.set_registry_record(f"{PREFIX}.port", str(self.node_a.port))
        api.portal.set_registry_record(f"{PREFIX}.protocol", "http")
        api.portal.set_registry_record(
            f"{PREFIX}.additional_nodes", f"127.0.0.1:{self.node_b.port}:http"
        )
        api.portal.set_registry_record(f"{PREFIX}.api_key", self.node_a.api_key)
        api.portal.set_registry_record(f"{PREFIX}.collection", "content")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", self.num_retries)
        api.portal.set_registry_record(
            f"{PREFIX}.healthcheck_interval_seconds", self.healthcheck_interval
        )
        # A failed search must show up as a failure here, not as quietly
        # correct catalog results.
        api.portal.set_registry_record(f"{PREFIX}.raise_search_exception", True)
        api.portal.set_registry_record(f"{PREFIX}.enabled", True)

        self.connector = getUtility(ITypesenseConnector)
        self.reset_client()

    def tearDown(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        api.portal.set_registry_record(f"{PREFIX}.raise_search_exception", False)
        api.portal.set_registry_record(f"{PREFIX}.additional_nodes", "")
        self.connector.data.client = None
        transaction.abort()

    # -- helpers ------------------------------------------------------

    def reset_client(self):
        """Drop the cached client, so the next request starts at node A.

        The client keeps its node rotation and its health flags, so a fresh
        one is the only way to be sure which node a request is tried on
        first.
        """
        self.connector.data.client = None

    def flush(self):
        transaction.commit()

    def make(self, id_, **kw):
        return api.content.create(
            container=self.portal, type="Document", id=id_, **kw
        )

    @staticmethod
    def searches(node):
        return [
            params
            for method, path, _body, params in node.requests
            if method == "GET" and path.rstrip("/").endswith("/documents/search")
        ]

    @staticmethod
    def imports(node):
        return [
            body
            for method, path, body, _params in node.requests
            if method == "POST" and path.rstrip("/").endswith("/documents/import")
        ]

    def search(self, **query):
        catalog = api.portal.get_tool("portal_catalog")
        return catalog.searchResults(**query)


class TestSearchFailover(FailoverBase):
    """A search issued while the primary is down still answers."""

    def setUp(self):
        super().setUp()
        for name in ("alpha", "bravo", "charlie"):
            self.make(name, title=f"Aardvark {name.capitalize()}")
        self.flush()

    def test_a_search_survives_the_primary_node_going_away(self):
        self.node_a.stop()
        self.reset_client()

        results = self.search(SearchableText="Aardvark")

        self.assertEqual(3, len(results))
        self.assertEqual(
            ["Aardvark Alpha", "Aardvark Bravo", "Aardvark Charlie"],
            sorted(brain.Title for brain in results),
        )

    def test_the_surviving_node_is_the_one_that_answers(self):
        self.node_a.stop()
        self.reset_client()

        self.search(SearchableText="Aardvark")

        self.assertTrue(
            self.searches(self.node_b),
            "The search never reached the second node.",
        )

    def test_paging_past_the_first_bulk_also_fails_over(self):
        """Failover has to hold for the follow-up request, not just the first.

        ``TypesenseResult`` fetches later pages lazily, so a result set that
        outlives the node it was opened against issues its second request to
        a different one.
        """
        api.portal.set_registry_record(f"{PREFIX}.bulk_size", 2)
        self.reset_client()

        results = self.search(SearchableText="Aardvark", sort_on="sortable_title")
        self.assertEqual(3, len(results))

        self.node_a.stop()
        before = len(self.searches(self.node_b))

        # The third result lives in the second bulk, which has not been
        # fetched yet.
        self.assertEqual("Aardvark Charlie", results[2].Title)

        pages = [
            params.get("page") for params in self.searches(self.node_b)[before:]
        ]
        self.assertIn(["2"], pages, "The second page was never fetched.")

    def test_a_write_reaches_the_cluster_with_the_primary_down(self):
        self.node_a.stop()
        self.reset_client()

        self.make("late", title="Aardvark Late")
        self.flush()

        titles = [doc.get("Title") for doc in self.node_b.all_documents()]
        self.assertIn("Aardvark Late", titles)
        self.assertTrue(
            self.imports(self.node_b),
            "The import never reached the second node.",
        )

    def test_a_node_known_to_be_down_is_not_tried_again(self):
        """The first failure costs an extra request; the rest must not.

        Retrying a node that has already refused a connection is the
        difference between one slow search and every search being slow, which
        is what ``healthcheck_interval_seconds`` is for.
        """
        self.node_a.stop()
        self.reset_client()

        self.search(SearchableText="Aardvark")
        after_first = len(self.searches(self.node_b))

        self.search(SearchableText="Aardvark")
        self.search(SearchableText="Aardvark")

        self.assertEqual(
            after_first + 2,
            len(self.searches(self.node_b)),
            "Each later search should cost exactly one request.",
        )


class TestFailoverNeedsRetries(FailoverBase):
    """``num_retries`` is what pays for failover; at zero there is none."""

    num_retries = 0

    def setUp(self):
        super().setUp()
        self.make("alpha", title="Aardvark Alpha")
        self.flush()

    def test_without_retries_a_dead_primary_is_not_failed_over(self):
        self.node_a.stop()
        self.reset_client()
        before = len(self.searches(self.node_b))

        with self.assertRaises(Exception):
            self.search(SearchableText="Aardvark")

        self.assertEqual(
            before,
            len(self.searches(self.node_b)),
            "With num_retries=0 the search must not reach the second node.",
        )

    def test_the_site_still_answers_without_retries(self):
        """The catalog fallback is what keeps the site up when retries cannot."""
        api.portal.set_registry_record(f"{PREFIX}.raise_search_exception", False)
        self.node_a.stop()
        self.reset_client()

        results = self.search(SearchableText="Aardvark")

        self.assertIn("Aardvark Alpha", [brain.Title for brain in results])


class TestWholeClusterDown(FailoverBase):
    """Every node gone is still not allowed to take the site down."""

    def setUp(self):
        super().setUp()
        self.make("alpha", title="Aardvark Alpha")
        self.flush()

    def test_all_nodes_down_falls_back_to_the_catalog(self):
        api.portal.set_registry_record(f"{PREFIX}.raise_search_exception", False)
        self.node_a.stop()
        self.node_b.stop()
        self.reset_client()

        results = self.search(SearchableText="Aardvark")

        self.assertIn("Aardvark Alpha", [brain.Title for brain in results])


class TestNodeRecovery(FailoverBase):
    """A node that comes back is used again once its health check is due."""

    healthcheck_interval = 0

    def setUp(self):
        super().setUp()
        self.make("alpha", title="Aardvark Alpha")
        self.flush()

    def test_a_recovered_node_is_used_again(self):
        self.node_a.stop()
        self.reset_client()
        self.search(SearchableText="Aardvark")

        self.node_a.start()
        before = len(self.searches(self.node_a))
        # The client compares whole seconds, so a node marked unhealthy this
        # second is not due for a health check until the next one.
        time.sleep(1.1)

        self.search(SearchableText="Aardvark")

        self.assertGreater(
            len(self.searches(self.node_a)),
            before,
            "The recovered node was never tried again.",
        )
