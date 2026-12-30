"""View to return a scoped search API key for the current user."""

import json
import time

from Products.Five.browser import BrowserView
from zope.component import getUtility
from zope.i18n import translate
from zope.interface import Interface, implementer

from plone.typesense import _, log
from plone.typesense.global_utilities.typesense import BACKEND_ERRORS
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.scoped_search import (
    KEY_LIFETIME,
    OutdatedCollection,
    generate_scoped_search_key,
)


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
        expires_at = int(time.time()) + KEY_LIFETIME
        try:
            search_api_key = manager.connector.search_key if manager.active else None
            if not search_api_key:
                response.setStatus(503)
                message = _("Browser search is not configured for this site.")
                return json.dumps({"error": translate(message, context=self.request)})
            collection = manager.connector.current_collection
            key = generate_scoped_search_key(search_api_key, collection, expires_at=expires_at)
        except BACKEND_ERRORS:
            response.setStatus(503)
            message = _("Typesense collection not found.")
            return json.dumps({"error": translate(message, context=self.request)})
        except OutdatedCollection as error:
            log.error("Browsers get no search keys: %s", error)
            response.setStatus(503)
            return json.dumps({"error": str(error)})
        except Exception:
            log.error("Could not generate a scoped search key.")
            response.setStatus(500)
            return json.dumps({"error": "Failed to generate scoped search key."})
        return json.dumps({"key": key, "collection": collection, "expires_at": expires_at})
