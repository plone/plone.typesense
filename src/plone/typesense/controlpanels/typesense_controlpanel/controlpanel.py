# -*- coding: utf-8 -*-
import json

from plone import api
from plone.app.registry.browser.controlpanel import (
    ControlPanelFormWrapper,
    RegistryEditForm,
)
from plone.restapi.controlpanels import RegistryConfigletPanel
from plone.z3cform import layout
from Products.statusmessages.interfaces import IStatusMessage
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from zope.component import getUtility
from z3c.form import button
from zope.component import adapter
from zope.component.hooks import getSite
from zope.interface import Interface
from plone.app.z3cform.widget import SingleCheckBoxBoolFieldWidget
from plone import schema
from plone.typesense import _
from plone.typesense.interfaces import IPloneTypesenseLayer
from plone.autoform import directives

class ITypesenseControlpanel(Interface):
    enabled = schema.Bool(
        title=_("Typesense integration enabled"),
        default=True,
        required=False,
    )

    collection = schema.TextLine(
        title=_("Name of Typesense collection"),
        default="content",
        required=True,
    )

    api_key = schema.TextLine(
        title=_("Typesense Admin API key"),
        default="",
        required=True,
    )

    host = schema.TextLine(
        title=_(
            "Typesense Host",
        ),
        description=_(
            "",
        ),
        default="localhost",
        required=False,
        readonly=False,
    )

    port = schema.TextLine(
        title=_(
            "Typesense Port",
        ),
        description=_(
            "",
        ),
        default="8108",
        required=False,
        readonly=False,
    )

    protocol = schema.TextLine(
        title=_(
            "Typesense Protocol",
        ),
        description=_(
            "For Typesense Cloud or other external setups use https!",
        ),
        default="http",
        required=False,
        readonly=False,
    )

    timeout = schema.Int(
        title=_(
            "Typesense connection timeout",
        ),
        description=_(
            "Connection timeout in seconds. It is passed straight to the "
            "client; the old default of 300 was documented as milliseconds "
            "but used as a five minute timeout.",
        ),
        required=False,
        default=10,
        # defaultFactory=get_default_timeout,
        readonly=False,
    )

    additional_nodes = schema.Text(
        title=_(
            u"Additional Typesense nodes",
        ),
        description=_(
            u"One node per line as host:port:protocol. The client fails over "
            u"between all nodes, so list the rest of the cluster here.",
        ),
        default=u"",
        required=False,
    )

    num_retries = schema.Int(
        title=_(
            u"Number of retries",
        ),
        description=_(
            u"How many times a failed request is retried before giving up.",
        ),
        default=3,
        required=False,
    )

    retry_interval_seconds = schema.Float(
        title=_(
            u"Retry interval (seconds)",
        ),
        description=_(
            u"How long to wait between retries.",
        ),
        default=1.0,
        required=False,
    )

    healthcheck_interval_seconds = schema.Int(
        title=_(
            u"Health check interval (seconds)",
        ),
        description=_(
            u"How long a node stays marked unhealthy before it is tried "
            u"again.",
        ),
        default=60,
        required=False,
    )

    ts_schema = schema.JSONField(
        title=_("Typesense Schema"),
        description=_("Enter a JSON-formatted Typesense schema configuration."),
        schema=json.dumps({}, indent=2),
        default={
            "name": None,
            "fields": [
                {"name": ".*", "type": "auto" },
                {"name": "cmf_uid", "type": "int64", "index": False,
                 "optional": True},
                {"name": "path", "type": "string", "sort": True},
                # Typesense filter_by has no prefix operator, so a subtree
                # query is expressed as an exact match against every ancestor
                # path. See indexes.TExtendedPathIndex.
                {"name": "path_parents", "type": "string[]", "facet": False},
                {"name": "path_depth", "type": "int32", "facet": False},
                {"name": "Title", "type": "string", "infix": True},
                {"name": "sortable_title", "type": "string", "sort": True},
                # GopipIndex yields an integer position, and nothing at all for
                # the site root, so this is int32 and optional -- not the
                # string it used to be declared as.
                {"name": "getObjPositionInParent", "type": "int32",
                 "sort": True, "optional": True},
                {"name": "Description", "type": "string"},
                {"name": "SearchableText", "type": "string", "infix": True},
                {"name": "language", "type": "string", "facet": True, "optional": True},
                {"name": "portal_type", "type": "string", "facet": True},
                {"name": "Type", "type": "string", "facet": True},
                # Content without a workflow has no review_state at all, so these
                # are optional: Typesense rejects the whole document if a
                # required field is missing.
                {"name": "review_state", "type": "string", "facet": True,
                 "optional": True},
                {"name": "total_comments", "type": "int32", "facet": False, "optional": True},
                {"name": "Subject", "type": "string[]", "facet": True,
                 "optional": True},
                {"name": "allowedRolesAndUsers", "type": "string[]", "facet": False,
                 "optional": True},
                {"name": "Date", "type": "int64", "facet": False},
                {"name": "created", "type": "int64", "facet": False},
                {"name": "modified", "type": "int64", "facet": False},
                {"name": "effective", "type": "int64", "facet": False},
                {"name": "expires", "type": "int64", "facet": False},
                # DateRangeIndex writes its two ends as flat int64 fields
                # rather than a nested object; the collection does not enable
                # nested fields.
                {"name": "effectiveRange1", "type": "int64", "facet": False,
                 "optional": True},
                {"name": "effectiveRange2", "type": "int64", "facet": False,
                 "optional": True},
            ],
            # No default_sorting_field: Typesense only accepts a numeric,
            # non-optional field there, and there is no natural one. Without
            # it results come back by relevance (_text_match), which is what
            # the query assembler asks for anyway.
            "token_separators": ["-"],
        },
        required=True,
    )

    ts_only_indexes = schema.List(
        title=_(
            u"Typesense only indexes",
        ),
        description=_(
            u"One index name per line.",
        ),
        value_type=schema.TextLine(
            title=u"index",
        ),
        default=["Title", "Description", "SearchableText"],
        required=False,
    )

    directives.widget(highlight=SingleCheckBoxBoolFieldWidget)
    highlight = schema.Bool(
        title=_(
            u'Highlight',
        ),
        description=_(
            u'',
        ),
        required=False,
        default=False,
        readonly=False,
    )

    highlight_start_tag = schema.TextLine(
        title=_(
            u'Highlight start tag',
        ),
        description=_(
            u'Markup put before each matched term in a result snippet.',
        ),
        default=u"<mark>",
        required=False,
    )

    highlight_end_tag = schema.TextLine(
        title=_(
            u'Highlight end tag',
        ),
        description=_(
            u'Markup put after each matched term in a result snippet.',
        ),
        default=u"</mark>",
        required=False,
    )

    highlight_fields = schema.List(
        title=_(
            u'Highlight fields',
        ),
        description=_(
            u'Which fields Typesense returns snippets for. One per line.',
        ),
        value_type=schema.TextLine(title=u"field"),
        default=["Title", "Description", "SearchableText"],
        required=False,
    )

    highlight_threshold = schema.Int(
        title=_(
            u'Highlight snippet length',
        ),
        description=_(
            u'How many characters of snippet to keep per result.',
        ),
        default=250,
        required=False,
    )

    bulk_size = schema.Int(
        title=_(
            u'Search page size',
        ),
        description=_(
            u'How many results one search request fetches. Results are '
            u'cached in blocks of this size, so a page of results beyond the '
            u'first block costs a second request. Raising it past what a '
            u'result page shows only transfers documents nobody asked for. '
            u'Typesense refuses more than 250.',
        ),
        required=False,
        default=50,
        # defaultFactory=get_default_bulk_size  ,
        readonly=False,
    )

    index_batch_size = schema.Int(
        title=_(
            u'Indexing batch size',
        ),
        description=_(
            u'How many documents one bulk import request carries during a '
            u'reindex or a sync. Bigger batches mean fewer round trips over '
            u'the whole site and more memory per request; lower it on a site '
            u'whose documents carry a lot of extracted file text.',
        ),
        required=False,
        default=100,
        readonly=False,
    )

    search_api_key = schema.TextLine(
        title=_(
            u'Typesense search-only API key',
        ),
        description=_(
            u'Optional. A search-only key is required by '
            u'@@typesense-scoped-search-key, which hands browser clients a key '
            u'scoped to their own permissions. Never put the admin key here.',
        ),
        default=u"",
        required=False,
    )

    directives.widget(raise_search_exception=SingleCheckBoxBoolFieldWidget)
    raise_search_exception = schema.Bool(
        title=_(
            u'Raise search exceptions',
        ),
        description=_(
            u'By default a failing Typesense search is logged and the query '
            u'falls back to portal_catalog, so the site keeps working. Enable '
            u'this while developing to see the error instead.',
        ),
        required=False,
        default=False,
        readonly=False,
    )


class TypesenseControlpanel(RegistryEditForm):
    schema = ITypesenseControlpanel
    schema_prefix = "plone.typesense.typesense_controlpanel"
    label = _("Typesense Controlpanel")

    @button.buttonAndHandler(_("Save"), name=None)
    def handleSave(self, action):
        self.save()

    def save(self):
        data, errors = self.extractData()

        if errors:
            self.status = self.formErrorsMessage
            return False
        old_collection_name = api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.collection"
        )
        old_collection_schema = api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.ts_schema"
        )

        self.applyChanges(data)

        # if collection name changed, initialize new collection
        # TODO migrate collection data
        ts_connector = getUtility(ITypesenseConnector)
        if old_collection_name != data.get("collection"):
            ts_connector.init_collection()
        elif old_collection_schema != data.get("ts_schema"):
            ts_connector.clear()
        return True

    @button.buttonAndHandler(_("Cancel"), name="cancel")
    def handleCancel(self, action):
        super().handleCancel(self, action)

    @button.buttonAndHandler(_("test connection"), name="test_connection")
    def handle_test_connection(self, action):
        """call typesense test connection view
        """
        ts_connector = getUtility(ITypesenseConnector)
        ts_client = ts_connector.get_client()
        status = ""
        try:
            healthy = ts_client.operations.is_healthy()
            if healthy:
                status = "Connection success, Typesense is healthy."
        except Exception as e:
            status = f"Typesense error:\n{e}"

        IStatusMessage(self.request).addStatusMessage(status, "info")
        self.request.response.redirect(self.request.getURL())

    @button.buttonAndHandler(_("clear and rebuild"), name="clear_and_rebuild")
    def handle_clear_and_rebuild(self, action):
        """ clear and rebuild collection from Plone
        """
        portal = api.portal.get()
        ts_connector = getUtility(ITypesenseConnector)
        # ts_client = ts_connector.get_client()
        self.objects = []
        batch_size = 100

        # def _index_object(obj, path):
        #     if not ICatalogAware.providedBy(obj):
        #         return
        #     self.objects.append(obj)
        #     if len(self.objects) >= batch_size:
        #         ts_connector.index(self.objects)
        #         self.objects = []
        #     if len(self.objects) > 0:
        #         ts_connector.index(self.objects)

        # portal.ZopeFindAndApply(portal, search_sub=True, apply_func=_index_object)
        # return self.index()



TypesenseControlpanelView = layout.wrap_form(
    TypesenseControlpanel, ControlPanelFormWrapper
)


@adapter(Interface, IPloneTypesenseLayer)
class TypesenseControlpanelConfigletPanel(RegistryConfigletPanel):
    """Control Panel endpoint"""

    schema = ITypesenseControlpanel
    configlet_id = "typesense_controlpanel-controlpanel"
    configlet_category_id = "Products"
    title = _("Typesense Controlpanel")
    group = ""
    schema_prefix = "plone.typesense.typesense_controlpanel"
