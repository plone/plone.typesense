"""The settings of plone.typesense."""

from plone import schema
from plone.app.z3cform.widget import SingleCheckBoxBoolFieldWidget
from plone.autoform import directives
from plone.typesense import _
from zope.interface import Interface

import json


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
        title=_("Additional Typesense schema options"),
        description=_(
            "The fields come from the indexes of portal_catalog. Add options here, such as a "
            "facet, a language for stemming, or fields of your own. Saving a change "
            "rebuilds the collection.",
        ),
        schema=json.dumps({}, indent=2),
        default={
            "fields": [
                {"name": ".*", "type": "auto"},
                {"name": "Subject", "type": "string[]", "facet": True},
                {"name": "Type", "type": "string", "facet": True},
                {"name": "language", "type": "string", "facet": True},
                {"name": "portal_type", "type": "string", "facet": True},
                {"name": "review_state", "type": "string", "facet": True},
            ],
        },
        required=True,
    )

    ts_only_indexes = schema.List(
        title=_(
            u"Indexes that Typesense answers",
        ),
        description=_(
            u"Queries with one of these indexes go to Typesense, one name per line. "
            u"@@typesense-indexes also removes their data from portal_catalog.",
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
            u'falls back to portal_catalog. There, an index that Typesense has taken '
            u'over finds nothing. Enable this while developing to see the error instead.',
        ),
        required=False,
        default=False,
        readonly=False,
    )
