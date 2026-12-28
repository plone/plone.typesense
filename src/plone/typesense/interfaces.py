from typing import Dict
from dataclasses import dataclass
from dataclasses import field
from zope.publisher.interfaces.browser import IDefaultBrowserLayer
from zope.interface import Interface


#: The field that tells which state of an item a document has, see ``queueprocessor.get_version``.
VERSION = "catalog_version"


class Unsupported(Exception):
    """Typesense cannot express this part of a query, portal_catalog has to evaluate it."""


class ITypesenseManager(Interface):
    """The entry point to Typesense for the read path."""


class IPloneTypesenseLayer(IDefaultBrowserLayer):
    """Marker interface that defines a browser layer."""


class ITypesenseSearchIndexQueueProcessor(Interface):
    """Collects what changes in portal_catalog and sends it to Typesense."""

    def index(obj, attributes=None):
        """Send the values of these indexes, or of all of them."""

    def unindex(uuid, path):
        """Delete a document."""

    def send_changes():
        """Send everything that has changed in this transaction so far."""


class ITypesenseSettings(Interface):
    """Alias for the control panel schema, used for registry lookups.

    ``manager.py`` reads records through this name.  The records themselves are
    defined by
    ``controlpanels.typesense_controlpanel.controlpanel.ITypesenseControlpanel``;
    importing that here would be circular, so the fields are declared where the
    control panel needs them and looked up by name from this interface.
    """


class IQueryAssembler(Interface):
    """Translates a Plone catalog query into a Typesense search payload."""

    def normalize(query):
        """Return ``(query, sort_by)``.

        Pops the Plone-only keys (``sort_on``, ``sort_order``, ``b_start``,
        ``b_size``, ``sort_limit``) off ``query`` and returns the Typesense
        ``sort_by`` string built from them.
        """

    def __call__(dquery):
        """Return the Typesense search parameters for ``dquery``."""


class IMappingAdapter(Interface):
    """Generates a Typesense collection schema from the Plone catalog."""

    def get_schema(collection_name=None):
        """Return a dict suitable for ``typesense.collections.create()``."""

    def get_field_names():
        """Return the set of field names the schema would contain."""


class IMappingProvider(Interface):
    """Contributes extra fields to the generated Typesense schema.

    Register as a named adapter on the catalog to add fields that no catalog
    index accounts for.
    """

    def get_fields():
        """Return a list of Typesense field definition dicts."""


class IAdditionalIndexDataProvider(Interface):
    """Contributes extra data to a document before it is sent to Typesense.

    Register as a named adapter on the content object.
    """

    def __call__(catalog, data):
        """Return a dict to merge into the document about to be indexed."""


@dataclass
class IndexingActions:
    """The documents to index completely, to update and to delete, by their ids."""

    index: Dict[str, dict] = field(default_factory=dict)
    reindex: Dict[str, dict] = field(default_factory=dict)
    unindex: Dict[str, str] = field(default_factory=dict)
    #: All paths an object had in the transaction, a move changes it.
    all_paths: Dict[str, set] = field(default_factory=dict)

    def remember_path(self, uuid, path):
        self.all_paths[uuid] = self.all_paths.get(uuid, set()) | {path}

    def copy(self):
        """Return an independent copy, the values are never changed in place."""
        return IndexingActions(
            dict(self.index), dict(self.reindex), dict(self.unindex), dict(self.all_paths)
        )

    def __len__(self):
        return len(self.index) + len(self.reindex) + len(self.unindex)
