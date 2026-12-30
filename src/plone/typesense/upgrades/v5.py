"""Remove server-managed Typesense settings from existing sites."""

from plone.typesense.utils import REGISTRY_PREFIX


def remove_legacy_settings(context):
    """Also purge obsolete records on a reinstall or uninstall without an upgrade."""
    records = context.portal_registry.records
    for name in (
        "host",
        "port",
        "protocol",
        "additional_nodes",
        "collection",
        "api_key",
        "search_api_key",
    ):
        key = f"{REGISTRY_PREFIX}.{name}"
        if key in records:
            del records[key]
