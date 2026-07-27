"""Pytest configuration for plone.typesense tests."""

from plone.typesense.testing import PLONE_TYPESENSE_ACCEPTANCE_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from pytest_plone import fixtures_factory


pytest_plugins = ["pytest_plone"]


globals().update(
    fixtures_factory(
        (
            (PLONE_TYPESENSE_ACCEPTANCE_TESTING, "acceptance"),
            (PLONE_TYPESENSE_FUNCTIONAL_TESTING, "functional"),
            (PLONE_TYPESENSE_INTEGRATION_TESTING, "integration"),
        )
    )
)
