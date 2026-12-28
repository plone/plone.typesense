"""Keep fields with a read permission out of Typesense.

A key for a browser limits the documents, but not the fields a browser can filter by. A field that
Typesense has could be guessed letter by letter, so its value must not get there at all.
"""

from AccessControl.PermissionRole import rolesForPermissionOn
from Acquisition import aq_base
from Acquisition import aq_inner
from Acquisition import aq_parent
from BTrees.OOBTree import OOBTree
from copy import copy
from plone import api
from plone.autoform.interfaces import READ_PERMISSIONS_KEY
from plone.behavior.interfaces import IBehaviorAssignable
from plone.dexterity.interfaces import IDexterityContent
from plone.dexterity.interfaces import IDexterityFTI
from plone.dexterity.schema import SCHEMA_CACHE
from plone.dexterity.utils import iterSchemata
from plone.dexterity.utils import iterSchemataForType
from plone.indexer.interfaces import IIndexableObject
from plone.supermodel.utils import mergedTaggedValueDict
from Products.CMFCore.utils import getToolByName
from ZODB.POSException import ConflictError
from zope.component import queryMultiAdapter
from zope.schema.interfaces import IField

from plone.typesense import log


#: Everybody has this permission.
PUBLIC = "zope.Public"

#: Usually everybody who finds an item has this permission as well, see ``is_viewable``.
VIEW = "zope2.View"

#: portal_catalog keeps the private fields here that the documents of the collection do not have.
REMOVED_FIELDS = "_typesense_private_fields"

#: The field of a Typesense document that names the private fields of its item.
PRIVATE_FIELDS = "private_fields"


def is_viewable(obj):
    """Return whether everybody who finds an item in portal_catalog may also view it.

    Finding takes "Access contents information", a workflow can grant "View" to fewer users.
    """
    catalog = api.portal.get_tool("portal_catalog")
    finders = {*queryMultiAdapter((obj, catalog), IIndexableObject).allowedRolesAndUsers}
    viewers = {*rolesForPermissionOn("View", obj)}
    if "Anonymous" in viewers:
        return True
    if "Anonymous" in finders:
        return False
    if "Authenticated" in viewers:
        return True
    acl_users = getToolByName(obj, "acl_users")
    viewers |= {
        f"user:{name}"
        for name, roles in acl_users._getAllLocalRoles(obj).items()
        if viewers.intersection(roles)
    }
    return finders <= viewers


def get_schemata(obj):
    """Return all schemata of an item, also those of behaviors that no form shows."""
    assignable = IBehaviorAssignable(obj, None)
    behaviors = assignable.enumerateBehaviors() if assignable is not None else ()
    schemata = [*iterSchemata(obj), *(behavior.interface for behavior in behaviors)]
    return list(dict.fromkeys(schemata))


def get_schemata_for_type(portal_type):
    """Return all schemata of a content type, also those of behaviors that no form shows."""
    behaviors = SCHEMA_CACHE.behavior_schema_interfaces(portal_type)
    return list(dict.fromkeys([*iterSchemataForType(portal_type), *behaviors]))


def restricted_fields(schemata, open_permissions=frozenset({PUBLIC, VIEW})):
    """Yield the schema, the name and the permission of each field with a read permission."""
    for schema in schemata:
        for name, permission in mergedTaggedValueDict(schema, READ_PERMISSIONS_KEY).items():
            if permission not in open_permissions:
                yield schema, name, permission


def get_restricted_fields(obj):
    """Return the schema, the name and the permission of the fields that not all finders may read."""
    if not IDexterityContent.providedBy(obj):
        return []
    fields = list(restricted_fields(get_schemata(obj), {PUBLIC}))
    if any(permission == VIEW for _schema, _name, permission in fields) and is_viewable(obj):
        fields = [field for field in fields if field[2] != VIEW]
    return fields


def get_private_fields():
    """Return pairs of a content type and the name of a field with a read permission."""
    return {
        (fti.getId(), name)
        for fti in api.portal.get_tool("portal_types").objectValues()
        if IDexterityFTI.providedBy(fti)
        for _schema, name, _permission in restricted_fields(get_schemata_for_type(fti.getId()))
    }


def get_restricted_names():
    """Return the names of all fields with a read permission, of all content types.

    An index with such a name stays in portal_catalog.
    """
    return {name for _portal_type, name in get_private_fields()}


def are_private_fields_removed(catalog):
    """Return whether the collection was built with the read permissions that fields have now.

    Otherwise it can still have the values of a field that was public then.
    """
    removed = getattr(aq_base(catalog), REMOVED_FIELDS, None)
    return removed is not None and get_private_fields() <= {*removed}


def remember_removed_fields(catalog, fields):
    """Remember the private fields that the documents of a new collection do not have."""
    fields = tuple(sorted(fields))
    if getattr(aq_base(catalog), REMOVED_FIELDS, None) != fields:
        setattr(catalog, REMOVED_FIELDS, fields)


def without_restricted_fields(obj, allowed=frozenset()):
    """Return ``obj`` as somebody without any of the read permissions knows it.

    This is a copy that is not saved. The indexers read it like the original, whatever text they
    put together. The second value is False if the copy still has a private value, for example
    because a behavior has a storage of its own.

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
        aq_base(public).__dict__.pop(name, None)
        if annotations:
            annotations.pop(f"{schema.__identifier__}.{name}", None)
    for schema, name, _permission in fields:
        if _has_own_value(schema, name, public):
            log.warning(
                "Typesense only gets the metadata of %s: %s.%s has a read permission and its own "
                "storage.",
                "/".join(obj.getPhysicalPath()),
                schema.__identifier__,
                name,
            )
            is_complete = False
    return public, is_complete


def _has_own_value(schema, name, obj):
    """Whether a field still has a value that is not just its default, or does not tell."""
    field = schema.get(name)
    if field is None:
        return False
    try:
        value = getattr(schema(obj, None), name, None)
        default = field.bind(obj).default if IField.providedBy(field) else None
    except ConflictError:
        raise
    except Exception:  # NOQA W0703 - an unknown value can be a secret
        log.debug("Could not read %s.%s", schema.__identifier__, name, exc_info=True)
        return True
    # 0 and False are values, but an empty text or list is none.
    if value is None or (hasattr(value, "__len__") and len(value) == 0):
        return False
    return value not in (getattr(field, "missing_value", None), default)
