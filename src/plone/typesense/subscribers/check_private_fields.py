"""Tell developers about private fields in portal_catalog."""

from transaction import TransactionManager
from zope.component import hooks

from Products.CMFPlone.interfaces import IPloneSiteRoot

from plone.typesense import log
from plone.typesense.exposed_fields import ExposedPrivateFields, check_private_fields
from plone.typesense.utils import is_installed


def refuse_profile(event):
    """Let the import of a profile fail that leaves private fields in portal_catalog."""
    if is_installed():
        check_private_fields()


def report_at_startup(event):
    """Log an error for each site with private fields in portal_catalog.

    It does not keep Zope from starting: the developer needs the site to remove an index.
    """
    connection = event.database.open(transaction_manager=TransactionManager())
    try:
        for site in _get_plone_sites(connection.root()["Application"]):
            _report(site)
    finally:
        connection.transaction_manager.abort()
        connection.close()


def _get_plone_sites(folder):
    for item in folder.objectValues():
        if IPloneSiteRoot.providedBy(item):
            yield item
        elif getattr(item, "meta_type", None) == "Folder":
            yield from _get_plone_sites(item)


def _report(site):
    path = "/".join(site.getPhysicalPath())
    try:
        with hooks.site(site):
            if is_installed():
                check_private_fields()
    except ExposedPrivateFields as error:
        log.error("%s: %s", path, error)
    except Exception:  # NOQA W0703 - a check must not keep Zope from starting
        log.exception("Could not check the private fields of %s.", path)
