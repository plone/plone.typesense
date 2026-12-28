"""Keys for browsers that search Typesense directly.

Each user gets a key from Plone. It is signed, and contains the search parameters that Typesense
applies to every search with this key, whatever the browser asks for.
"""

from contextlib import nullcontext
from zope.component import getUtility

import base64
import hashlib
import hmac
import json
import time

from plone import api
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.read_permissions import are_private_fields_removed
from plone.typesense.read_permissions import PRIVATE_FIELDS


#: How long a key is valid, in seconds. A user who leaves a group keeps the access that long.
KEY_LIFETIME = 15 * 60


class OutdatedCollection(Exception):
    """The collection can have values that have become private since the last rebuild."""

    def __init__(self):
        super().__init__(
            "Fields have become private since the last rebuild. Rebuild the collection first."
        )


def get_result_fields():
    """Return the fields a browser may read: the metadata columns of the catalog.

    Like a brain, a hit has no ``SearchableText``. The text of a PDF file can be megabytes long.
    A hit also names its private fields, so that the browser can ask Plone for them.
    """
    columns = api.portal.get_tool("portal_catalog").schema()
    first = ["id", "path", PRIVATE_FIELDS]
    return [*first, *sorted({*columns} - {*first})]


def get_search_params(collection_name, expires_at):
    """Return the parameters for all searches of the current user.

    The filter is the one of ``portal_catalog.searchResults``: roles, groups and publication dates.

    :raises OutdatedCollection: if the browser could read or guess values that are private now.
    """
    if not are_private_fields_removed(api.portal.get_tool("portal_catalog")):
        raise OutdatedCollection()
    manager = getUtility(ITypesenseManager)
    return {
        # Typesense 30 never answers if a browser wants to highlight a field without an index.
        **manager.get_highlight_params(),
        # A highlighted full field would return the whole text again.
        "highlight_full_fields": "none",
        "filter_by": manager.get_visible_filter(),
        "include_fields": ",".join(get_result_fields()),
        "collection": collection_name,
        "expires_at": expires_at,
    }


def _generate_scoped_key(search_api_key, params):
    """Generate a scoped search key locally using HMAC.

    This replicates the Typesense client's generate_scoped_search_key
    logic so we don't need a full client instance.

    :param search_api_key: The search-only API key
    :param params: dict of parameters to embed
    :returns: base64-encoded scoped key string
    """
    params_str = json.dumps(params)
    digest = base64.b64encode(
        hmac.new(
            search_api_key.encode("utf-8"),
            params_str.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest(),
    )
    key_prefix = search_api_key[:4]
    raw_scoped_key = f"{digest.decode('utf-8')}{key_prefix}{params_str}"
    return base64.b64encode(raw_scoped_key.encode("utf-8")).decode("utf-8")


def generate_scoped_search_key(search_api_key, collection_name, user=None, expires_at=None):
    """Generate a scoped search API key for a user.

    :param search_api_key: The search-only API key to scope
    :param collection_name: The collection name to restrict to
    :param user: The user to scope for (defaults to current user)
    :param expires_at: When the key expires, in seconds since the epoch
    :returns: scoped API key string
    :raises ValueError: if search_api_key is empty
    :raises OutdatedCollection: if the collection has to be rebuilt first
    """
    if not search_api_key:
        raise ValueError("A search-only API key is required to generate scoped keys")
    if expires_at is None:
        expires_at = int(time.time()) + KEY_LIFETIME
    with nullcontext() if user is None else api.env.adopt_user(user=user):
        params = get_search_params(collection_name, expires_at)
    return _generate_scoped_key(search_api_key, params)
