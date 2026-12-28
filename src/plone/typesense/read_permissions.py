"""Keep fields with a read permission out of Typesense.

A key for a browser limits the documents, but not the fields a browser can filter by. A field that
Typesense has could be guessed letter by letter, so its value must not get there at all.
"""

from Acquisition import aq_base
from Acquisition import aq_inner
from Acquisition import aq_parent
from BTrees.OOBTree import OOBTree
from copy import copy
from plone import api
from plone.autoform.interfaces import READ_PERMISSIONS_KEY
from plone.dexterity.interfaces import IDexterityContent
from plone.dexterity.interfaces import IDexterityFTI
from plone.dexterity.utils import iterSchemata
from plone.dexterity.utils import iterSchemataForType
from plone.supermodel.utils import mergedTaggedValueDict

from plone.typesense import log


#: Whoever finds an item has these permissions anyway.
OPEN_PERMISSIONS = frozenset({"zope.Public", "zope2.View"})

#: The field of a Typesense document that names the private fields of its item.
PRIVATE_FIELDS = "private_fields"

_MISSING = object()


def restricted_fields(schemata):
    """Yield the schema, the name and the permission of each field with a read permission."""
    for schema in schemata:
        for name, permission in mergedTaggedValueDict(schema, READ_PERMISSIONS_KEY).items():
            if permission not in OPEN_PERMISSIONS:
                yield schema, name, permission


def get_restricted_fields(obj):
    """Return the schema, the name and the permission of all fields with a read permission."""
    return list(restricted_fields(iterSchemata(obj))) if IDexterityContent.providedBy(obj) else []


def get_restricted_names():
    """Return the names of all fields with a read permission, of all content types.

    An index with such a name stays in portal_catalog.
    """
    return {
        name
        for fti in api.portal.get_tool("portal_types").objectValues()
        if IDexterityFTI.providedBy(fti)
        for _schema, name, _permission in restricted_fields(iterSchemataForType(fti.getId()))
    }


def without_restricted_fields(obj, allowed=frozenset()):
    """Return ``obj`` as somebody without any of the read permissions knows it.

    This is a copy that is not saved. The indexers read it like the original, whatever text they
    put together. The second value is False if a behavior keeps a value where it cannot be removed.

    :param allowed: names of private fields that the copy keeps.
    """
    fields = [field for field in get_restricted_fields(obj) if field[1] not in allowed]
    if not fields:
        return obj, True
    public = copy(aq_base(obj))
    annotations = getattr(public, "__annotations__", None)
    if annotations is not None:
        public.__annotations__ = annotations = OOBTree(annotations)
    public = public.__of__(aq_parent(aq_inner(obj)))
    is_complete = True
    for schema, name, _permission in fields:
        removed = [
            aq_base(public).__dict__.pop(name, _MISSING),
            (annotations or {}).pop(f"{schema.__identifier__}.{name}", _MISSING),
        ]
        if removed == [_MISSING, _MISSING] and _has_own_value(schema, name, public):
            log.warning(
                "Typesense does not get the text of %s: %s.%s has a read permission and its own "
                "storage.",
                "/".join(obj.getPhysicalPath()),
                schema.__identifier__,
                name,
            )
            is_complete = False
    return public, is_complete


def _has_own_value(schema, name, obj):
    """Whether a field still has a value that is not just its default."""
    field = schema.get(name)
    behavior = schema(obj, None)
    if field is None or behavior is None:
        return False
    value = getattr(behavior, name, None)
    return bool(value) and value not in (field.missing_value, field.bind(obj).default)
