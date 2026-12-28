"""What the indexes may read of an item with private fields."""

from inspect import isroutine

from plone.typesense.indexer_code import find_indexer
from plone.typesense.indexer_code import get_allowed_fields
from plone.typesense.read_permissions import without_restricted_fields


#: The metadata of an item, together with the attributes that Plone reads for them.
METADATA = {
    "Creator": ("creators",),
    "Date": (),
    "Description": ("description",),
    "Subject": ("subject",),
    "Title": ("title",),
    "Type": (),
    "UID": (),
    "allowedRolesAndUsers": (),
    "created": (),
    "effective": (),
    "end": (),
    "expires": (),
    "getId": ("id",),
    "getObjPositionInParent": (),
    "getPhysicalPath": (),
    "id": (),
    "is_default_page": (),
    "is_folderish": (),
    "modified": (),
    "object_provides": (),
    "portal_type": (),
    "review_state": (),
    "sortable_title": ("Title", "title"),
    "start": (),
}

#: The packages whose code reads nothing else for them.
CORE_PACKAGES = (
    "OFS",
    "Products.CMFCore",
    "Products.CMFPlone",
    "plone.app.event",
    "plone.app.uuid",
    "plone.dexterity",
)


class ItemSources:
    """Has the attributes of an item, each read from a copy without the private values.

    An indexer that has declared private fields gets a copy of its own with these fields.  If a
    copy cannot be freed of the private values, only the metadata of Plone has a value.
    """

    def __init__(self, obj, catalog, wrap):
        self._obj = obj
        self._catalog = catalog
        self._wrap = wrap
        self._copies = {}
        self._public, self.is_complete = self._get_copy(frozenset())

    def _get_copy(self, allowed):
        if allowed not in self._copies:
            public, is_complete = without_restricted_fields(self._obj, allowed)
            self._copies[allowed] = self._wrap(public), is_complete
        return self._copies[allowed]

    def __getattr__(self, name):
        if name.startswith("_"):
            return getattr(self.__dict__["_public"], name)
        indexer = find_indexer(self._obj, self._catalog, name)
        source, is_complete = self._get_copy(get_allowed_fields(indexer))
        if not is_complete and not self._is_metadata(name):
            raise AttributeError(name)
        return getattr(source, name)

    def _is_metadata(self, name):
        """Whether Plone itself provides this name, an add-on could use a private value for it."""
        return name in METADATA and all(
            _is_from_core(find_indexer(self._obj, self._catalog, used))
            for used in (name, *METADATA[name])
        )


def _is_from_core(provider):
    provider = getattr(provider, "callable", provider)
    if isinstance(provider, property):
        provider = provider.fget
    if not isroutine(provider) and not hasattr(type(provider), "__get__"):
        # A default of the class, the copy has the value itself.
        return True
    module = getattr(provider, "__module__", None) or ""
    return any(f"{module}.".startswith(f"{package}.") for package in CORE_PACKAGES)
