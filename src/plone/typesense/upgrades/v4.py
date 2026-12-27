"""Store exact values and bring back deleted text indexes."""

from plone.typesense import maintenance
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.replacement import add_deleted_text_indexes
from plone.typesense.replacement import fill_indexes
from plone.typesense.replacement import replace_indexes
from zope.component import getUtility


def upgrade(context):
    """Upgrade from profile version 3 to 4.

    The filters need fields that older documents do not have, so all of them are sent again.
    Sites that deleted their text indexes get stand-ins for them, because Plone checks whether an
    index exists before it searches.
    """
    context.runImportStepFromProfile("profile-plone.typesense:default", "plone.app.registry")
    deleted = add_deleted_text_indexes()
    if getUtility(ITypesenseConnector).enabled:
        maintenance.reindex_site()
        replace_indexes(deleted)
    elif deleted:
        fill_indexes(deleted)
