# -*- coding: utf-8 -*-
from Products.CMFPlone.interfaces import INonInstallable
from zope.component import queryUtility
from zope.interface import implementer

from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector


@implementer(INonInstallable)
class HiddenProfiles(object):
    def getNonInstallableProfiles(self):
        """Hide uninstall profile from site-creation and quickinstaller."""
        return [
            "plone.typesense:uninstall",
        ]

    def getNonInstallableProducts(self):
        """Hide the upgrades package from site-creation and quickinstaller."""
        return ["plone.typesense.upgrades"]


def post_install(context):
    """Create the Typesense collection so the site can index straight away.

    A missing or unreachable Typesense server must not break installing the
    add-on: the collection is also created lazily on the first write, and the
    control panel is where you fix the connection details.
    """
    connector = queryUtility(ITypesenseConnector)
    if connector is None or not connector.enabled:
        return
    try:
        connector.init_collection()
    except Exception as exc:  # noQA - install must not fail on a bad connection
        log.warning(
            "Could not create the Typesense collection during installation "
            "(%s). Check the connection settings in the Typesense control "
            "panel; the collection is also created on the first write.",
            exc,
        )


def uninstall(context):
    """Leave the Typesense data alone on uninstall.

    Dropping the collection would silently destroy an index that can take
    hours to rebuild, and uninstalling an add-on is not a request to delete
    data. Use the Typesense control panel or @@typesense-convert to do that
    deliberately.
    """
    connector = queryUtility(ITypesenseConnector)
    if connector is None:
        return
    try:
        name = connector.collection_base_name
    except Exception:  # noQA - the registry records may already be gone
        return
    log.info(
        "plone.typesense uninstalled. The Typesense collection '%s' was kept; "
        "delete it in Typesense if you no longer need it.",
        name,
    )
