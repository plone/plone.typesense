# -*- coding: utf-8 -*-
"""Send every catalogued object to Typesense again."""

from zope.interface import Interface, implementer

from plone.typesense import maintenance
from plone.typesense.views.base import MaintenanceView


class ITypesenseReindexCollection(Interface):
    """Marker Interface for ITypesenseReindexCollection"""


@implementer(ITypesenseReindexCollection)
class TypesenseReindexCollection(MaintenanceView):
    """Reindex the whole site into the existing Typesense collection.

    Documents are extracted through the IndexProcessor, the same code path a
    normal edit takes, and sent in batches of ``index_batch_size``.
    """

    def _run(self):
        return self._guarded(lambda: maintenance.reindex_site(self.connector))

    #: The template refers to this name.
    @property
    def reindex_results(self):
        return self.results
