"""Choose which indexes of portal_catalog Typesense takes over."""

from plone import api

from plone.typesense import _
from plone.typesense.catalogindex import replaced_indexes
from plone.typesense.replacement import is_replaceable
from plone.typesense.replacement import MissingDocuments
from plone.typesense.replacement import PLONE_TEXT_INDEXES
from plone.typesense.replacement import replace_indexes
from plone.typesense.replacement import restore_indexes
from plone.typesense.views.base import MaintenanceView


#: Plone updates permissions with a search by path, and must hide content without Typesense, too.
STAYS_IN_THE_CATALOG = ("UID", "path", "allowedRolesAndUsers", "effectiveRange")


class TypesenseIndexes(MaintenanceView):
    def _run(self):
        names = self.request.form.get("names", [])
        names = [names] if isinstance(names, str) else names
        if "restore" in self.request.form:
            # This has to work without Typesense as well.
            return {"restored": restore_indexes(names)}
        return self._guarded(lambda: self._replace(names))

    def _replace(self, names):
        names = [name for name in names if name not in STAYS_IN_THE_CATALOG]
        try:
            return {"replaced": replace_indexes(names)}
        except MissingDocuments as error:
            self.error = _(
                "Typesense lacks ${count} documents. Rebuild the collection first.",
                mapping={"count": error.count},
            )
            return None

    def indexes(self):
        catalog = api.portal.get_tool("portal_catalog")
        replaced = replaced_indexes(catalog)
        return [
            {
                "name": name,
                "type": catalog._catalog.getIndex(name).meta_type,
                "is_replaced": name in replaced,
                "is_selectable": name in replaced
                or (name not in STAYS_IN_THE_CATALOG and is_replaceable(catalog, name)),
                "advice": self._advice(name),
            }
            for name in sorted(catalog.indexes(), key=lambda n: (n not in PLONE_TEXT_INDEXES, n))
        ]

    @staticmethod
    def _advice(name):
        if name in PLONE_TEXT_INDEXES:
            return _("Recommended: saves the most space and makes saving faster.")
        if name in STAYS_IN_THE_CATALOG:
            return _("Stays in the catalog: Plone needs it to protect content at any time.")
        return ""
