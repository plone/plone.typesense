"""Find private fields that portal_catalog would show or let guess.

The catalog does not know the read permission of a field: ``@search`` returns its metadata column to
everybody who finds the item, and answers everybody who filters by its index.
"""

from plone import api
from plone.app.dexterity.textindexer.behavior import IDexterityTextIndexer
from plone.app.dexterity.textindexer.directives import SEARCHABLE_KEY
from plone.dexterity.interfaces import IDexterityFTI
from plone.dexterity.schema import SCHEMA_CACHE
from plone.dexterity.utils import iterSchemataForType
from plone.supermodel.utils import mergedTaggedValueList

from plone.typesense.read_permissions import restricted_fields


class ExposedPrivateFields(Exception):
    """portal_catalog has private fields. The message tells developers how to change that."""

    def __init__(self, problems):
        self.problems = problems
        lines = "\n".join(f"- {problem}" for problem in problems)
        super().__init__(
            "portal_catalog must not have private fields. It does not check their read permission, "
            "so everybody who finds an item could read or guess them:\n"
            f"{lines}\n"
            "Change catalog.xml or the schema, and remove from existing sites what they have "
            "already. If the index or the column belongs to other content, rename the field. See "
            "'Fields with a read permission' in docs/browser-search.md of plone.typesense."
        )


def check_private_fields():
    """Raise ``ExposedPrivateFields`` if portal_catalog has a private field of any content type.

    Call it in the tests of a package to check its content types. It cannot see what a custom
    indexer with another name reads.
    """
    problems = [
        f"'{name}' of the content type '{portal_type}' ({permission}): {', '.join(advice)}"
        for portal_type, name, permission, advice in _find_exposed_fields()
    ]
    if problems:
        raise ExposedPrivateFields(problems)


def _find_exposed_fields():
    catalog = api.portal.get_tool("portal_catalog")._catalog
    sources = {
        name: {name, *(getattr(index, "getIndexSourceNames", tuple)() or ())}
        for name, index in catalog.indexes.items()
    }
    for fti in api.portal.get_tool("portal_types").objectValues():
        if not IDexterityFTI.providedBy(fti):
            continue
        portal_type = fti.getId()
        has_text_indexer = any(
            registration.interface is IDexterityTextIndexer
            for registration in SCHEMA_CACHE.behavior_registrations(portal_type)
        )
        for schema, name, permission in restricted_fields(iterSchemataForType(portal_type)):
            advice = [
                f"remove the index '{index}'"
                for index, attributes in sorted(sources.items())
                if name in attributes
            ]
            if name in catalog.schema:
                advice.append(f"remove the metadata column '{name}'")
            if has_text_indexer and _is_searchable(schema, name):
                advice.append("do not mark it as searchable")
            if advice:
                yield portal_type, name, permission, advice


def _is_searchable(schema, name):
    return name in {entry[1] for entry in mergedTaggedValueList(schema, SEARCHABLE_KEY)}
