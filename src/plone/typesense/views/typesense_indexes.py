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


#: Every page needs these many times, and a request takes longer than a lookup in the catalog.
FAST_IN_THE_CATALOG = ("UID", "path", "allowedRolesAndUsers", "effectiveRange")


class TypesenseIndexes(MaintenanceView):
    def _run(self):
        names = self.request.form.get("names", [])
        names = [names] if isinstance(names, str) else names
        if "restore" in self.request.form:
            # This has to work without Typesense as well.
            return {"restored": restore_indexes(names)}
        return self._guarded(lambda: self._replace(names))

    def _replace(self, names):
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
                "is_replaceable": is_replaceable(catalog, name),
                "advice": self._advice(name),
            }
            for name in sorted(catalog.indexes(), key=lambda n: (n not in PLONE_TEXT_INDEXES, n))
        ]

    @staticmethod
    def _advice(name):
        if name in PLONE_TEXT_INDEXES:
            return _("Recommended: saves the most space and makes saving faster.")
        if name in FAST_IN_THE_CATALOG:
            return _("Not recommended: every page needs it, and the catalog is faster.")
        return ""
