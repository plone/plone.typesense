import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from plone.app.robotframework.testing import REMOTE_LIBRARY_BUNDLE_FIXTURE
from plone.app.testing import (
    PLONE_FIXTURE,
    FunctionalTesting,
    IntegrationTesting,
    PloneSandboxLayer,
    applyProfile,
)
from plone.testing import z2


class TestCredentials:
    """A per-test private credential, independent of the worker running pytest."""

    __test__ = False

    def __init__(self, cleanup):
        directory = TemporaryDirectory()
        cleanup(directory.cleanup)
        self.path = Path(directory.name) / "typesense.json"
        environment = patch.dict(os.environ, CREDENTIALS_DIRECTORY=directory.name)
        environment.start()
        cleanup(environment.stop)

    def configure(
        self,
        port,
        *,
        additional_nodes=None,
        search_key=None,
        alias="dev-site-content",
        index_key="test-key",
        alias_key="test-alias",
        host="127.0.0.1",
        protocol="http",
    ):
        entry = {"alias": alias, "index_key": index_key, "alias_key": alias_key}
        if search_key:
            entry["search_key"] = search_key
        config = {
            "endpoint": f"{protocol}://{host}:{port}",
            "sites": {"/plone": entry},
            "additional_nodes": additional_nodes or [],
        }
        self.path.touch(mode=0o600)
        self.path.write_text(json.dumps(config))


class PloneTypesenseLayer(PloneSandboxLayer):
    defaultBases = (PLONE_FIXTURE,)

    def setUpZope(self, app, configurationContext):
        # Load any other ZCML that is required for your tests.
        # The z3c.autoinclude feature is disabled in the Plone fixture base
        # layer.
        import plone.app.dexterity
        import plone.typesense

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
#     ./start-typesense.sh .venv/bin/python -m pytest \
#         src/plone/typesense/tests/test_real_typesense_search.py
#
# Without TYPESENSE_TEST_SERVER the tests using it skip, so the suite still
# runs anywhere.
# ---------------------------------------------------------------------------

REAL_TYPESENSE_HOST = "127.0.0.1"
REAL_TYPESENSE_PORT = os.environ.get("TYPESENSE_PORT", "")
REAL_TYPESENSE_PROTOCOL = "http"
REAL_TYPESENSE_API_KEY = os.environ.get("TYPESENSE_API_KEY")
REAL_TYPESENSE_COLLECTION = os.environ.get("TYPESENSE_COLLECTION", "plone-test-content")


def real_typesense_available():
    """Whether a real Typesense server is meant to be used, and answers."""
    if (
        os.environ.get("TYPESENSE_TEST_SERVER") != "1"
        or not REAL_TYPESENSE_API_KEY
        or not REAL_TYPESENSE_PORT.isdecimal()
        or not 1024 <= int(REAL_TYPESENSE_PORT) <= 65535
        or int(REAL_TYPESENSE_PORT) in (8108, 8119)
    ):
        return False
    url = f"{REAL_TYPESENSE_PROTOCOL}://{REAL_TYPESENSE_HOST}:{REAL_TYPESENSE_PORT}/health"
    try:
        return httpx.get(url, timeout=2, trust_env=False).status_code == 200
    except Exception:
        return False


def skip_without_real_typesense(test_case):
    """Skip decorator for tests that need a live server."""
    return unittest.skipUnless(
        real_typesense_available(),
        "No real Typesense server. Run ./start-typesense.sh and set TYPESENSE_TEST_SERVER=1.",
    )(test_case)


class RealTypesenseLayer(PloneTypesenseLayer):
    """Point the add-on at a real Typesense server instead of a fake."""

    def testSetUp(self):
        super().testSetUp()
        if not self.admin:
            return
        self._cleanup = []
        self.credentials = TestCredentials(self._cleanup.append)
        self.configure()

    def configure(self, **options):
        self.credentials.configure(
            REAL_TYPESENSE_PORT,
            host=REAL_TYPESENSE_HOST,
            protocol=REAL_TYPESENSE_PROTOCOL,
            index_key=self.keys["index_key"]["value"],
            alias_key=self.keys["alias_key"]["value"],
            alias=REAL_TYPESENSE_COLLECTION,
            **options,
        )

    def testTearDown(self):
        if self.admin:
            for cleanup in reversed(self._cleanup):
                cleanup()
        super().testTearDown()

    def setUpPloneSite(self, portal):
        self.admin = None
        if not real_typesense_available():
            return
        super().setUpPloneSite(portal)
        prefix = "plone.typesense.typesense_controlpanel"
        registry = portal.portal_registry
        import typesense
        from plone.typesense.deployment.server import key_specs

        self.admin = typesense.Client({
            "nodes": [f"{REAL_TYPESENSE_PROTOCOL}://{REAL_TYPESENSE_HOST}:{REAL_TYPESENSE_PORT}"],
            "api_key": REAL_TYPESENSE_API_KEY,
        })
        self.keys = {}
        for field, actions, scope in key_specs(REAL_TYPESENSE_COLLECTION, False):
            self.keys[field] = self.admin.keys.create({
                "description": f"plone.typesense test {field}",
                "actions": actions,
                "collections": [scope],
            })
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

    def tearDownPloneSite(self, portal):
        if self.admin:
            for key in self.keys.values():
                self.admin.keys[key["id"]].delete()
        super().tearDownPloneSite(portal)


PLONE_TYPESENSE_REAL_FIXTURE = RealTypesenseLayer()


PLONE_TYPESENSE_REAL_FUNCTIONAL_TESTING = FunctionalTesting(
    bases=(PLONE_TYPESENSE_REAL_FIXTURE,),
    name="PloneTypesenseLayer:RealFunctionalTesting",
)
