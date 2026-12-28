from plone.registry.interfaces import IRegistry
from Products.ZCatalog import ZCatalog
from Products.ZCatalog.CatalogBrains import AbstractCatalogBrain
from zope.component import getUtility
from zope.component import queryUtility
from plone.typesense import log
from plone.typesense.controlpanels.typesense_controlpanel.controlpanel import (
    ITypesenseControlpanel,
)


#: The prefix the control panel records are registered under.  It has to be
#: passed to ``forInterface``, otherwise the accessor looks up unprefixed keys,
#: finds nothing, and every setting silently reads as ``None``.
REGISTRY_PREFIX = "plone.typesense.typesense_controlpanel"

#: Used when the registry cannot be read at all (no site, add-on not installed
#: yet).  Kept in sync with the ``ts_only_indexes`` default in the control panel
#: schema.
DEFAULT_TS_ONLY_INDEXES = frozenset({"Title", "Description", "SearchableText"})


def get_settings():
    """Return ITypesenseControlpanel values, or None if they are unavailable.

    The registry itself may be missing — during site creation, or outside a
    Plone site — so the lookup has to be inside the guard too.
    """
    try:
        registry = getUtility(IRegistry)
        settings = registry.forInterface(
            ITypesenseControlpanel, check=False, prefix=REGISTRY_PREFIX
        )
    except Exception:  # noQA
        settings = None
    return settings


def is_installed() -> bool:
    """Whether the current site has the settings of this package."""
    registry = queryUtility(IRegistry)
    return registry is not None and f"{REGISTRY_PREFIX}.enabled" in registry


def get_ts_only_indexes() -> set:
    """Names of the indexes that live in Typesense but not in portal_catalog.

    Always a ``set`` — callers do set arithmetic on the result.
    """
    settings = get_settings()
    try:
        indexes = settings.ts_only_indexes
    except (KeyError, AttributeError):
        return set(DEFAULT_TS_ONLY_INDEXES)
    if indexes is None:
        return set(DEFAULT_TS_ONLY_INDEXES)
    return set(indexes)


def get_brain_from_path(zcatalog: ZCatalog, path: str) -> AbstractCatalogBrain:
    rid = zcatalog.uids.get(path)
    if isinstance(rid, int):
        try:
            return zcatalog[rid]
        except KeyError:
            log.error(f"Couldn't get catalog entry for path: {path}")
    else:
        log.error(f"Got a key for path that is not integer: {path}")
    return None

