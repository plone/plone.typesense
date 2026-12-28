"""Pytest configuration for plone.typesense tests."""

from plone.typesense.testing import PLONE_TYPESENSE_ACCEPTANCE_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from pytest_plone import fixtures_factory


pytest_plugins = ["pytest_plone"]


# Robot acceptance tests are driven by zope.testrunner and a live ZServer:
#
#     bin/test -s plone.typesense --all
#
# Collecting them under pytest only produces an error about a missing layer
# fixture, because robotsuite builds its suite through test_suite().
collect_ignore = ["src/plone/typesense/tests/test_robot.py"]


globals().update(
    fixtures_factory(
        (
            (PLONE_TYPESENSE_ACCEPTANCE_TESTING, "acceptance"),
            (PLONE_TYPESENSE_FUNCTIONAL_TESTING, "functional"),
            (PLONE_TYPESENSE_INTEGRATION_TESTING, "integration"),
        )
    )
)
