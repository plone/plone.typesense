"""A failure of Typesense during a commit must not keep the content from being saved.

An unreachable Typesense used to raise ``httpx.ConnectError`` out of the indexing queue while the
transaction was finishing, which broke all content operations.  The content lives in the ZODB
regardless of the search backend, so such failures are logged, and the documents are sent later.
"""

from unittest import mock

import httpx
import transaction
from typesense import exceptions as typesense_exceptions

from plone.typesense.queueprocessor import get_unsent
from plone.typesense.tests.test_transactions import TransactionTestCase
from plone.uuid.interfaces import IUUID


class TestCommitResilience(TransactionTestCase):
    def setUp(self):
        super().setUp()
        # Typesense is left alone for some seconds after a failure.
        self.addCleanup(setattr, self.connector, "_unavailable", None)

    def save(self, error=None):
        """Change the page while Typesense raises this error, and return the documents sent."""
        self.connector._unavailable = None
        with mock.patch.object(self.connector, "index", side_effect=error) as index:
            self.page.title = "Croissant"
            self.page.reindexObject()
            self.flush()
        index.assert_called_once()
        return index.call_args.args[0]

    def test_a_failure_does_not_keep_the_content_from_being_saved(self):
        for error in (
            httpx.ConnectError("[Errno 111] Connection refused"),
            httpx.ReadTimeout("timed out"),
            typesense_exceptions.TypesenseClientError("boom"),
        ):
            with self.subTest(error), self.assertLogs("plone.typesense", "ERROR"):
                self.save(error)
                transaction.abort()
                self.assertEqual("Croissant", self.page.title)
                self.assertIn(IUUID(self.page), get_unsent(self.catalog))

    def test_a_failure_leaves_nothing_in_the_queue(self):
        with self.assertLogs("plone.typesense", "ERROR"):
            self.save(httpx.ConnectError("[Errno 111] Connection refused"))
        with mock.patch.object(self.connector, "index") as index:
            self.flush()
        index.assert_not_called()

    def test_without_a_failure(self):
        self.assertIn(IUUID(self.page), [document["id"] for document in self.save()])
        self.assertEqual({}, get_unsent(self.catalog))

    def test_a_bug_is_not_hidden(self):
        with self.assertRaises(ValueError):
            self.save(ValueError("programming error"))
        transaction.abort()
        self.assertEqual("Bagel with cheese", self.page.title)
