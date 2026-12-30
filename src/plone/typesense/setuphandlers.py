from Products.CMFPlone.interfaces import INonInstallable
from zope.component import queryUtility
from zope.interface import implementer

from plone.typesense import log
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.queueprocessor import forget_documents
from plone.typesense.replacement import restore_indexes


@implementer(INonInstallable)
class HiddenProfiles:
    def getNonInstallableProfiles(self):
        return ["plone.typesense:uninstall"]

    def getNonInstallableProducts(self):
        return ["plone.typesense.upgrades"]


def _get_connector():
    return queryUtility(ITypesenseConnector)


def _connected(*, uninstalling=False):
    connector = _get_connector()
    if connector is None:
        log.warning("Typesense connector utility not found.")
    elif not uninstalling and not connector.enabled:
        log.info("Typesense integration is not enabled.")
    else:
        try:
            connector.test_connection()
        except Exception:
            log.warning("Could not connect to Typesense. Check the server credentials.")
        else:
            return connector
    return None


def post_install(context):
    """The first write retries initialization if the server is not ready yet."""
    connector = _connected()
    if connector is not None:
        try:
            connector.init_collection()
        except Exception:
            log.warning("Could not initialize the Typesense collection.")


def uninstall(context):
    """Restore the catalog even if the configured collection cannot be removed."""
    restore_indexes()
    forget_documents()
    # The uninstall profile has already removed the enabled record.
    connector = _connected(uninstalling=True)
    if connector is not None:
        try:
            connector.remove_collection()
        except Exception:
            log.warning("Could not remove the Typesense collection. Check the server.")
