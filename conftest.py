"""Pytest configuration for plone.typesense tests."""

import os

from plone.typesense.testing import PLONE_TYPESENSE_ACCEPTANCE_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_FUNCTIONAL_TESTING
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING
from pytest_plone import fixtures_factory


pytest_plugins = ["pytest_plone"]

# Never let profile installation in a test connect to the operator's server.
os.environ.pop('PLONE_TYPESENSE_CREDENTIALS', None)
os.environ.pop('CREDENTIALS_DIRECTORY', None)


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
