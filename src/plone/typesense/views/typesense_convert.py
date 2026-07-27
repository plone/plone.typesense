"""Recreate the Typesense collection from the current Plone catalog."""

from zope.interface import Interface, implementer

from plone.typesense import maintenance
from plone.typesense.views.base import MaintenanceView


class ITypesenseConvert(Interface):
    """Marker Interface for ITypesenseConvert"""


@implementer(ITypesenseConvert)
class TypesenseConvert(MaintenanceView):
    """Drop the collection, recreate it from the configured schema, refill it.

    This is the one to use after changing the schema in the control panel:
    unlike a plain reindex it cannot leave behind documents the new schema
    would reject.
    """

    def _run(self):
        return self._guarded(
            lambda: maintenance.reindex_site(self.connector, clear=True)
        )

    #: The template refers to this name.
    @property
    def convert_results(self):
        return self.results
