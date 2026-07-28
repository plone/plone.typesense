# -*- coding: utf-8 -*-
from plone.app.robotframework.testing import REMOTE_LIBRARY_BUNDLE_FIXTURE
from plone.app.testing import applyProfile
from plone.app.testing import FunctionalTesting
from plone.app.testing import IntegrationTesting
from plone.app.testing import PLONE_FIXTURE
from plone.app.testing import PloneSandboxLayer
from plone.testing import z2
from zope.component import queryUtility

import os
import unittest
import urllib.request

import plone.typesense


class PloneTypesenseLayer(PloneSandboxLayer):

    defaultBases = (PLONE_FIXTURE,)

    def setUpZope(self, app, configurationContext):
        # Load any other ZCML that is required for your tests.
        # The z3c.autoinclude feature is disabled in the Plone fixture base
        # layer.
        import plone.app.dexterity

        self.loadZCML(package=plone.app.dexterity)
        import plone.restapi

        self.loadZCML(package=plone.restapi)
        self.loadZCML(package=plone.typesense)

    def setUpPloneSite(self, portal):
        applyProfile(portal, "plone.typesense:default")


PLONE_TYPESENSE_FIXTURE = PloneTypesenseLayer()


PLONE_TYPESENSE_INTEGRATION_TESTING = IntegrationTesting(
    bases=(PLONE_TYPESENSE_FIXTURE,),
    name="PloneTypesenseLayer:IntegrationTesting",
)


PLONE_TYPESENSE_FUNCTIONAL_TESTING = FunctionalTesting(
    bases=(PLONE_TYPESENSE_FIXTURE,),
    name="PloneTypesenseLayer:FunctionalTesting",
)


PLONE_TYPESENSE_ACCEPTANCE_TESTING = FunctionalTesting(
    bases=(
        PLONE_TYPESENSE_FIXTURE,
        REMOTE_LIBRARY_BUNDLE_FIXTURE,
        z2.ZSERVER_FIXTURE,
    ),
    name="PloneTypesenseLayer:AcceptanceTesting",
)


# ---------------------------------------------------------------------------
# Testing against a real Typesense server
#
# The fake in tests/fake_typesense.py proves what Plone sends and enforces the
# rules Typesense documents, but it cannot prove a real server accepts it.
# This layer points the add-on at an actual instance.
#
#     ./start-typesense.sh
#     TYPESENSE_TEST_SERVER=1 .venv/bin/python -m pytest \
#         src/plone/typesense/tests/test_real_typesense_search.py
#
# Without TYPESENSE_TEST_SERVER the tests using it skip, so the suite still
# runs anywhere.
# ---------------------------------------------------------------------------

REAL_TYPESENSE_HOST = os.environ.get("TYPESENSE_HOST", "localhost")
REAL_TYPESENSE_PORT = os.environ.get("TYPESENSE_PORT", "8108")
REAL_TYPESENSE_PROTOCOL = os.environ.get("TYPESENSE_PROTOCOL", "http")
REAL_TYPESENSE_API_KEY = os.environ.get("TYPESENSE_API_KEY", "xyz")
REAL_TYPESENSE_COLLECTION = os.environ.get(
    "TYPESENSE_COLLECTION", "plone-typesense-test"
)


def real_typesense_available():
    """Whether a real Typesense server is meant to be used, and answers."""
    if not os.environ.get("TYPESENSE_TEST_SERVER"):
        return False
    url = (
        f"{REAL_TYPESENSE_PROTOCOL}://{REAL_TYPESENSE_HOST}:"
        f"{REAL_TYPESENSE_PORT}/health"
    )
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def skip_without_real_typesense(test_case):
    """Skip decorator for tests that need a live server."""
    return unittest.skipUnless(
        real_typesense_available(),
        "No real Typesense server. Run ./start-typesense.sh and set "
        "TYPESENSE_TEST_SERVER=1.",
    )(test_case)


class RealTypesenseLayer(PloneTypesenseLayer):
    """Point the add-on at a real Typesense server instead of a fake."""

    @staticmethod
    def _reset_client():
        """Drop the connector's cached client so new settings take effect.

        The client is cached per thread, and the profile's post_install builds
        one before this layer has had a chance to write the host and port —
        so without this every test would talk to localhost.
        """
        from plone.typesense.global_utilities.typesense import ITypesenseConnector

        connector = queryUtility(ITypesenseConnector)
        if connector is not None:
            connector.data.client = None

    def testSetUp(self):
        super().testSetUp()
        self._reset_client()

    def testTearDown(self):
        self._reset_client()
        super().testTearDown()

    def setUpPloneSite(self, portal):
        super().setUpPloneSite(portal)
        prefix = "plone.typesense.typesense_controlpanel"
        registry = portal.portal_registry
        registry[f"{prefix}.host"] = REAL_TYPESENSE_HOST
        registry[f"{prefix}.port"] = REAL_TYPESENSE_PORT
        registry[f"{prefix}.protocol"] = REAL_TYPESENSE_PROTOCOL
        registry[f"{prefix}.api_key"] = REAL_TYPESENSE_API_KEY
        registry[f"{prefix}.collection"] = REAL_TYPESENSE_COLLECTION
        registry[f"{prefix}.enabled"] = True
        registry[f"{prefix}.ts_only_indexes"] = [
            "Title",
            "Description",
            "SearchableText",
        ]
        # Surface a Typesense error instead of quietly serving catalog
        # results: a fallback would make these tests pass for the wrong
        # reason.
        registry[f"{prefix}.raise_search_exception"] = True
        self._reset_client()


PLONE_TYPESENSE_REAL_FIXTURE = RealTypesenseLayer()


PLONE_TYPESENSE_REAL_FUNCTIONAL_TESTING = FunctionalTesting(
    bases=(PLONE_TYPESENSE_REAL_FIXTURE,),
    name="PloneTypesenseLayer:RealFunctionalTesting",
)
