"""Move indexes from portal_catalog to Typesense, and back."""

from Acquisition import aq_base
from Products.ZCTextIndex.ZCTextIndex import ZCTextIndex
from zope.component import getUtility

from plone import api
from plone.registry.interfaces import IRegistry
from plone.typesense import _, log, maintenance
from plone.typesense.catalogindex import TypesenseIndex, replaced_indexes
from plone.typesense.errors import LocalizedError
from plone.typesense.indexes import TGopipIndex, get_index
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.read_permissions import get_restricted_names
from plone.typesense.utils import REGISTRY_PREFIX, get_ts_only_indexes

#: How Plone sets up the text indexes that older versions of this package had deleted.
PLONE_TEXT_INDEXES = ("Title", "Description", "SearchableText")


#: Plone updates permissions with a search by path, and must hide content without Typesense, too.
STAYS_IN_THE_CATALOG = ("UID", "path", "allowedRolesAndUsers", "effectiveRange")


class IrreplaceableIndexes(LocalizedError, ValueError):
    """Typesense cannot answer the queries of these indexes."""

    def __init__(self, names):
        super().__init__(names)
        message = _(
            "Typesense cannot replace these indexes: ${names}",
            mapping={"names": ", ".join(names)},
        )
        self.messages = (message,)


class MissingDocuments(LocalizedError, ValueError):
    """Typesense does not have all documents of portal_catalog."""

    def __init__(self, count):
        super().__init__(count)
        message = _(
            "Typesense lacks ${count} documents. Rebuild the collection first.",
            mapping={"count": count},
        )
        self.messages = (message,)


class _TextIndexSettings:
    index_type = "Okapi BM25 Rank"
    lexicon_id = "plone_lexicon"

    def __init__(self, name):
        self.doc_attr = name


def _set_index(catalog, index):
    zcatalog = catalog._catalog
    zcatalog.indexes = {**zcatalog.indexes, index.getId(): aq_base(index)}


def is_replaceable(catalog, name):
    """Return whether Typesense can answer all queries of an index.

    The position in the folder is not stored in an index at all, see ``TGopipIndex``. Typesense
    does not get the values of fields with a read permission.
    """
    if name in get_restricted_names():
        return False
    index = get_index(catalog, name)
    return index is not None and not isinstance(index, TGopipIndex)


def replace_indexes(names, is_experiment=False):
    """Drop the data of indexes in portal_catalog, Typesense answers their queries from now on.

    Raises ``ValueError`` and changes nothing if Typesense cannot do that yet.

    :param is_experiment: also accept the indexes in ``STAYS_IN_THE_CATALOG``. Plone cannot update
        permissions then while Typesense is down.
    """
    catalog = api.portal.get_tool("portal_catalog")
    names = set(names) - replaced_indexes(catalog)
    if not names:
        return []
    impossible = sorted(
        name
        for name in names
        if not is_replaceable(catalog, name)
        or (name in STAYS_IN_THE_CATALOG and not is_experiment)
    )
    if impossible:
        raise IrreplaceableIndexes(impossible)
    missing = dict(maintenance.catalog_documents()).keys() - maintenance.typesense_uids()
    if missing:
        raise MissingDocuments(len(missing))
    for name in names:
        _set_index(catalog, TypesenseIndex(catalog._catalog.getIndex(name)))
    _clear_unused_lexicons(catalog)
    _set_ts_only_indexes(get_ts_only_indexes() | names)
    log.info("Typesense replaces the indexes %s.", ", ".join(sorted(names)))
    return sorted(names)


def restore_indexes(names=None):
    """Fill the replaced indexes of portal_catalog again, all of them by default."""
    catalog = api.portal.get_tool("portal_catalog")
    replaced = replaced_indexes(catalog)
    names = sorted(replaced if names is None else replaced.intersection(names))
    if not names:
        return []
    for name in names:
        _set_index(catalog, catalog._catalog.indexes[name].replaced)
    fill_indexes(names)
    log.info("portal_catalog has the indexes %s again.", ", ".join(names))
    return names


def fill_indexes(names):
    """Fill empty indexes of portal_catalog, which answers their queries from now on."""
    with getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense").paused():
        api.portal.get_tool("portal_catalog").reindexIndex(tuple(names), None)
    _set_ts_only_indexes(get_ts_only_indexes() - set(names))


def add_deleted_text_indexes():
    """Bring back the text indexes that sites had to delete with older versions."""
    catalog = api.portal.get_tool("portal_catalog")
    deleted = [
        name
        for name in PLONE_TEXT_INDEXES
        if name in get_ts_only_indexes() and name not in catalog.indexes()
    ]
    for name in deleted:
        catalog.addIndex(name, "ZCTextIndex", _TextIndexSettings(name))
    return deleted


def _set_ts_only_indexes(names):
    registry = getUtility(IRegistry)
    # The uninstall profile has removed the settings already.
    if f"{REGISTRY_PREFIX}.ts_only_indexes" in registry:
        registry[f"{REGISTRY_PREFIX}.ts_only_indexes"] = sorted(names)


def _clear_unused_lexicons(catalog):
    """A lexicon keeps every word ever indexed, which is only useful to a filled index."""
    used = {
        index.lexicon_id
        for index in catalog._catalog.indexes.values()
        if isinstance(aq_base(index), ZCTextIndex)
    }
    for name in catalog.objectIds("ZCTextIndex Lexicon"):
        if name not in used:
            catalog[name].clear()
