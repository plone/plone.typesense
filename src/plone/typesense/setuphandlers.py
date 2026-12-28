# -*- coding: utf-8 -*-
from Products.CMFPlone.interfaces import INonInstallable
from zope.component import queryUtility
from zope.interface import implementer

from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.queueprocessor import forget_documents
from plone.typesense.replacement import restore_indexes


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


def _get_connector():
    """The Typesense connector utility, or None if it is not registered."""
    return queryUtility(ITypesenseConnector)


def post_install(context):
    """Create the Typesense collection so the site can index straight away.

    Neither a missing server nor a schema Typesense refuses may break
    installing the add-on: the collection is created lazily on the first write
    too, and the control panel is where the connection gets fixed.
    """
    connector = _get_connector()
    if connector is None:
        log.warning(
            "Typesense connector utility not found; skipping collection setup."
        )
        return
    if not connector.enabled:
        log.info(
            "Typesense integration is not enabled; skipping collection setup."
        )
        return
    try:
        connector.test_connection()
    except Exception as exc:  # noQA - installation must still succeed
        log.warning(
            "Could not connect to Typesense during installation (%s). Check "
            "the settings in the Typesense control panel.",
            exc,
        )
        return
    try:
        connector.init_collection()
    except Exception as exc:  # noQA - installation must still succeed
        log.warning(
            "Could not initialize the Typesense collection (%s).", exc
        )


def uninstall(context):
    """Drop the Typesense collection this site owns.

    Uninstalling through the uninstall profile is a deliberate act, and an
    abandoned collection would go on consuming memory in a server that no
    longer has anything writing to it.  Nothing is lost that cannot be
    rebuilt: the collection is derived entirely from the ZODB catalog, and
    @@typesense-convert recreates it.
    """
    restore_indexes()
    forget_documents()
    connector = _get_connector()
    if connector is None:
        log.warning(
            "Typesense connector utility not found; skipping collection removal."
        )
        return
    if not connector.enabled:
        log.info(
            "Typesense integration is not enabled; skipping collection removal."
        )
        return
    try:
        connector.test_connection()
    except Exception as exc:  # noQA - uninstalling must still succeed
        log.warning(
            "Could not connect to Typesense during uninstall (%s). The "
            "collection was left in place; remove it in Typesense if you no "
            "longer need it.",
            exc,
        )
        return

    client = connector.get_client()
    name = connector.collection_base_name
    if not name:
        log.info("No Typesense collection configured; nothing to remove.")
        return

    # The collection is normally reached through an alias, so resolve it
    # first: deleting the alias name alone would leave the real collection.
    target = name
    alias = None
    try:
        alias = client.aliases[name]
        target = alias.retrieve().get("collection_name") or name
    except Exception:  # noQA - no alias is a perfectly normal setup
        alias = None

    try:
        client.collections[target].delete()
        log.info("Deleted Typesense collection '%s'.", target)
    except Exception as exc:  # noQA
        log.warning("Could not delete Typesense collection '%s': %s", target, exc)
        return

    if alias is not None:
        try:
            alias.delete()
        except Exception as exc:  # noQA
            log.warning("Could not delete Typesense alias '%s': %s", name, exc)
