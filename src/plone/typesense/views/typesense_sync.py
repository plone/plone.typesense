"""Repair drift between the Plone catalog and the Typesense collection."""

from zope.interface import Interface, implementer

from plone.typesense import maintenance
from plone.typesense.views.base import MaintenanceView


class ITypesenseSync(Interface):
    """Marker Interface for ITypesenseSync"""


@implementer(ITypesenseSync)
class TypesenseSync(MaintenanceView):
    """Compare UIDs both ways and fix the difference.

    Indexes what Plone has and Typesense does not, deletes documents for
    content Plone no longer knows about.  Much cheaper than a full reindex,
    which is what makes it the one to run on a schedule.
    """

    def _run(self):
        return self._guarded(lambda: maintenance.synchronize(self.connector))

    #: The template refers to this name.
    @property
    def sync_results(self):
        return self.results
