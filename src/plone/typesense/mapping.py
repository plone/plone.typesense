"""Generate the schema of the Typesense collection from the indexes of portal_catalog."""

from plone.typesense import log
from plone.typesense.indexes import EXACT_PREFIX
from plone.typesense.indexes import get_index
from plone.typesense.interfaces import IMappingAdapter
from plone.typesense.interfaces import IMappingProvider
from plone.typesense.interfaces import VERSION
from plone.typesense.read_permissions import get_restricted_names
from plone.typesense.read_permissions import PRIVATE_FIELDS
from plone.typesense.text import WORD_SEPARATORS
from zope.component import getAdapters
from zope.interface import implementer


@implementer(IMappingAdapter)
class MappingAdapter:
    """Generates a Typesense collection schema from the catalog indexes."""

    def __init__(self, catalog):
        self.catalog = catalog

    def get_schema(self, collection_name=None, custom=None):
        """Return the arguments for ``typesense.collections.create()``.

        ``custom`` is the schema from the control panel.  Its field options are kept, such as
        ``facet`` or ``stem``, except for what the searches of this package rely on.
        """
        custom = custom or {}
        fields = {field["name"]: field for field in self._build_fields()}
        for field in custom.get("fields", []):
            fields[field["name"]] = self._customize(fields.get(field["name"]), field)
        return {
            **custom,
            "name": collection_name or "",
            "fields": list(fields.values()),
            "token_separators": list(WORD_SEPARATORS),
        }

    @staticmethod
    def _customize(generated, custom):
        if generated is None:
            return {"type": "auto", "optional": True, **custom}
        if generated["name"].removeprefix(EXACT_PREFIX) == "allowedRolesAndUsers":
            return generated
        if generated.get("index") is False:
            # Nothing searches this field, so the control panel decides about it.
            return {"type": "auto", **custom, "optional": True}
        return {**custom, **generated}

    def _build_fields(self):
        fields = {}
        catalog = getattr(self.catalog, "_catalog", self.catalog)
        restricted = get_restricted_names()
        for name in catalog.indexes:
            if name in restricted:
                continue
            index = get_index(catalog, name)
            if index is None:
                log.warning("Typesense has no equivalent for the index %s, skipping it.", name)
                continue
            fields |= {field["name"]: field for field in index.get_schema()}
        fields[PRIVATE_FIELDS] = {
            "name": PRIVATE_FIELDS, "type": "string[]", "index": False, "optional": True
        }
        fields[VERSION] = {"name": VERSION, "type": "string", "index": False, "optional": True}
        for _name, provider in getAdapters((self.catalog,), IMappingProvider):
            for field in provider.get_fields():
                fields.setdefault(field["name"], field)
        return list(fields.values())

    def get_field_names(self):
        return {field["name"] for field in self._build_fields()}


def convert_catalog_to_typesense(catalog, collection_name=None):
    return MappingAdapter(catalog).get_schema(collection_name=collection_name)


def detect_schema_changes(catalog, current_schema):
    """Compare the catalog indexes with the ``current_schema`` of a collection.

    Returns ``added`` and ``removed`` fields, and ``type_changed`` with both types.
    """
    proposed = {field["name"]: field for field in MappingAdapter(catalog)._build_fields()}
    current = {field["name"]: field for field in current_schema.get("fields", [])}
    current.pop(".*", None)
    changed = [
        {"name": name, "catalog_type": proposed[name]["type"], "typesense_type": field["type"]}
        for name, field in sorted(current.items())
        if name in proposed
        and "auto" not in (proposed[name]["type"], field["type"])
        and proposed[name]["type"] != field["type"]
    ]
    return {
        "added": [proposed[name] for name in sorted(proposed.keys() - current.keys())],
        "removed": [current[name] for name in sorted(current.keys() - proposed.keys())],
        "type_changed": changed,
    }
