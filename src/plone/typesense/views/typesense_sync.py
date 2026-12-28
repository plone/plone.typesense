"""Repair drift between the Plone catalog and the Typesense collection."""

from zope.interface import Interface, implementer

from plone import api
from plone.typesense import maintenance
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.views.base import MaintenanceView


class ITypesenseSync(Interface):
    """Marker Interface for ITypesenseSync"""


@implementer(ITypesenseSync)
class TypesenseSync(MaintenanceView):
    """Compare the documents with the catalog and fix the difference.

    Indexes what Typesense does not have or only in an older version, deletes documents for
    content Plone no longer knows about.  Much cheaper than a full reindex,
    which is what makes it the one to run on a schedule.
    """

    def _run(self):
        return self._guarded(lambda: maintenance.synchronize(self.connector))

    @property
    def unsent(self):
        """How many documents changed while Typesense was down, searches leave them out."""
        return len(get_unsent(api.portal.get_tool("portal_catalog")))

    #: The template refers to this name.
    @property
    def sync_results(self):
        return self.results
