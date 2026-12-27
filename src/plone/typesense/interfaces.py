from typing import Dict
from typing import List
from typing import Tuple
from dataclasses import dataclass
from dataclasses import field
from Products.CMFCore.interfaces import IIndexQueueProcessor
from zope.publisher.interfaces.browser import IDefaultBrowserLayer
from zope.interface import Interface

class Unsupported(Exception):
    """Typesense cannot express this part of a query, portal_catalog has to evaluate it."""


class ITypesenseManager(Interface):
    """The entry point to Typesense for the read path."""


class IPloneTypesenseLayer(IDefaultBrowserLayer):
    """Marker interface that defines a browser layer."""


class ITypesenseSearchIndexQueueProcessor(IIndexQueueProcessor):
    """Index queue processor for Typesense."""


class ITypesenseSettings(Interface):
    """Alias for the control panel schema, used for registry lookups.

    ``manager.py`` reads records through this name.  The records themselves are
    defined by
    ``controlpanels.typesense_controlpanel.controlpanel.ITypesenseControlpanel``;
    importing that here would be circular, so the fields are declared where the
    control panel needs them and looked up by name from this interface.
    """


class IReindexActive(Interface):
    """Marker put on the request while a full catalog rebuild is running.

    The IndexProcessor uses it to decide that every attribute has to be
    collected, rather than only the ones the catalog asked for.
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

    index: Dict[str, dict]
    reindex: Dict[str, dict]
    unindex: Dict[str, dict]
    uuid_path: Dict[str, str]
    #: All paths an object had in the transaction, a move changes it.
    all_paths: Dict[str, set] = field(default_factory=dict)

    def remember_path(self, uuid, path):
        self.uuid_path[uuid] = path
        self.all_paths.setdefault(uuid, set()).add(path)

    def __len__(self):
        size = 0
        size += len(self.index)
        size += len(self.reindex)
        size += len(self.unindex)
        return size

    def all(self) -> List[Tuple[str, str, Dict]]:
        all_data = []
        for attr, action in (
            ("index", "index"),
            ("reindex", "update"),
            ("unindex", "delete"),
        ):
            action_data = [
                (uuid, data) for uuid, data in getattr(self, attr, {}).items()
            ]
            if action_data:
                all_data.extend([(action, uuid, data) for uuid, data in action_data])
        return all_data

