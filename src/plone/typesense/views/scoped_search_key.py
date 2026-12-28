"""View to return a scoped search API key for the current user."""

import json
import time

from Products.Five.browser import BrowserView
from zope.component import getUtility
from zope.interface import Interface, implementer

from plone.typesense import log
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.scoped_search import (
    KEY_LIFETIME,
    OutdatedCollection,
    generate_scoped_search_key,
)
from plone.typesense.utils import get_settings


class IScopedSearchKeyView(Interface):
    """Marker Interface for IScopedSearchKeyView"""


@implementer(IScopedSearchKeyView)
class ScopedSearchKeyView(BrowserView):
    """Return a scoped Typesense search key for the current user.

    The user can only find with it what a search in Plone finds.

    Returns JSON: {"key": "<scoped_key>", "collection": "<name>", "expires_at": <seconds>}
    """

    def __call__(self):
        response = self.request.response
        response.setHeader("Content-Type", "application/json")
        # A cache must not give the key of one user to another one.
        response.setHeader("Cache-Control", "private, no-store")

        manager = getUtility(ITypesenseManager)
        search_api_key = getattr(get_settings(), "search_api_key", None)
        if not manager.active or not search_api_key:
            response.setStatus(503)
            return json.dumps(
                {"error": "Scoped search keys are not configured. "
                 "Set a search-only API key in the Typesense control panel."}
            )

        collection = manager.collection_name
        expires_at = int(time.time()) + KEY_LIFETIME
        try:
            key = generate_scoped_search_key(search_api_key, collection, expires_at=expires_at)
        except OutdatedCollection as error:
            log.error("Browsers get no search keys: %s", error)
            response.setStatus(503)
            return json.dumps({"error": str(error)})
        except Exception:  # NOQA W0703 - no key is better than one that finds too much
            log.exception("Could not generate a scoped search key.")
            response.setStatus(500)
            return json.dumps({"error": "Failed to generate scoped search key."})
        return json.dumps({"key": key, "collection": collection, "expires_at": expires_at})
