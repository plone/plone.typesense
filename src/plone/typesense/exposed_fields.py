"""Find private fields that portal_catalog would show or let guess.

The catalog does not know the read permission of a field: ``@search`` returns its metadata column to
everybody who finds the item, and answers everybody who filters by its index.
"""

from plone import api
from plone.app.dexterity.textindexer.behavior import IDexterityTextIndexer
from plone.app.dexterity.textindexer.directives import SEARCHABLE_KEY
from plone.app.dexterity.textindexer.indexer import dynamic_searchable_text_indexer
from plone.app.dexterity.textindexer.interfaces import IDynamicTextIndexExtender
from plone.dexterity.interfaces import IDexterityFTI
from plone.dexterity.schema import SCHEMA_CACHE
from plone.dexterity.utils import resolveDottedName
from plone.supermodel.utils import mergedTaggedValueList
from zope.component import getSiteManager
from zope.interface import providedBy

from plone.typesense import _
from plone.typesense.errors import LocalizedError
from plone.typesense.indexer_code import (
    find_indexer,
    get_allowed_fields,
    get_source_names,
    get_used_names,
)
from plone.typesense.read_permissions import get_schemata_for_type, restricted_fields


class ExposedPrivateFields(LocalizedError):
    """portal_catalog has private fields. The message tells developers how to change that."""

    messages = (
        _(
            "portal_catalog must not have private fields. It does not check their read permission, "
            "so everybody who finds an item could read or guess them:"
        ),
        _(
            "Change catalog.xml, the schema or the indexer, and remove from existing sites what "
            "they have already. If the index, the column or the indexer belongs to other content, "
            "rename the field. If the result of an indexer gives nothing private away, mark it "
            "with plone.typesense.indexer_code.allow_private_fields. See 'Fields with a read "
            "permission' in docs/browser-search.md of plone.typesense."
        ),
    )

    def __init__(self, problems):
        """Each problem has a message id for the field and a list of them with advice."""
        super().__init__()
        self.problems = problems

    def render(self, get_text):
        introduction, conclusion = map(get_text, self.messages)
        problems = [
            f"- {get_text(field)}: {', '.join(map(get_text, advice))}"
            for field, advice in self.problems
        ]
        return "\n".join([introduction, *problems, conclusion])


def check_private_fields():
    """Raise ``ExposedPrivateFields`` if portal_catalog has a private field of any content type.

    Call it in the tests of a package to check its content types and indexers.
    """
    problems = [
        (
            _(
                "'${name}' of the content type '${type}' (${permission})",
                mapping={"name": name, "type": portal_type, "permission": permission},
            ),
            advice,
        )
        for portal_type, name, permission, advice in _find_exposed_fields()
    ]
    if problems:
        raise ExposedPrivateFields(problems)


def _find_exposed_fields():
    catalog = api.portal.get_tool("portal_catalog")
    for fti in api.portal.get_tool("portal_types").objectValues():
        if not IDexterityFTI.providedBy(fti):
            continue
        portal_type = fti.getId()
        fields = list(restricted_fields(get_schemata_for_type(portal_type)))
        if not fields:
            continue
        has_text_indexer = any(
            registration.interface is IDexterityTextIndexer
            for registration in SCHEMA_CACHE.behavior_registrations(portal_type)
        )
        readers = list(_find_readers(fti, catalog, has_text_indexer))
        for schema, name, permission in fields:
            advice = _get_advice(name, catalog._catalog, readers)
            if has_text_indexer and _is_searchable(schema, name):
                advice.append(_("do not mark it as searchable"))
            if advice:
                yield portal_type, name, permission, advice


def _get_advice(name, catalog, readers):
    advice = [
        _("remove the index '${name}'", mapping={"name": index_name})
        for index_name, index in sorted(catalog.indexes.items())
        if name in {index_name, *get_source_names(index)}
    ]
    if name in catalog.schema:
        advice.append(_("remove the metadata column '${name}'", mapping={"name": name}))
    for source, reader, used_names in readers:
        if source != name and name in used_names:
            path = f"{reader.__module__}.{getattr(reader, '__qualname__', source)}"
            advice.append(
                _(
                    "do not read it in ${path} for '${name}'",
                    mapping={"path": path, "name": source},
                )
            )
    return advice


def _find_readers(fti, catalog, has_text_indexer):
    """Yield the catalog name, the indexer and the names in its code for a content type."""
    content_class = resolveDottedName(fti.klass)
    # It only tells the interfaces of the content type, so it does not need any values.
    item = content_class.__new__(content_class)
    item.portal_type = fti.getId()
    sources = {*catalog._catalog.schema}.union(
        *(get_source_names(index) for index in catalog._catalog.indexes.values())
    )
    readers = [(source, find_indexer(item, catalog, source)) for source in sorted(sources)]
    if has_text_indexer:
        extenders = getSiteManager().adapters.lookupAll(
            (providedBy(item),), IDynamicTextIndexExtender
        )
        readers += [("SearchableText", extender) for _name, extender in extenders]
    for source, reader in readers:
        # The marks of the fields already tell what the indexer of plone.textindexer reads.
        if reader is not None and reader is not dynamic_searchable_text_indexer:
            used_names = get_used_names(reader, content_class) - get_allowed_fields(reader)
            yield source, reader, used_names


def _is_searchable(schema, name):
    return name in {entry[1] for entry in mergedTaggedValueList(schema, SEARCHABLE_KEY)}
