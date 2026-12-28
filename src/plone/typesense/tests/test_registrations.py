"""The package's ZCML has to actually register what README.md documents.

Four complete modules used to be dead code purely because nothing included
them: the catalog patches, the REST services, and three of the four browser
views.  These tests fail the moment one of those registrations disappears
again.
"""

import unittest

from plone import api
from plone.app.testing import TEST_USER_ID
from plone.app.testing import setRoles
from zope.component import getGlobalSiteManager
from zope.component import getUtility
from zope.component import queryMultiAdapter
from zope.interface import alsoProvides

from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.interfaces import IPloneTypesenseLayer
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.testing import PLONE_TYPESENSE_INTEGRATION_TESTING


class RegistrationTestBase(unittest.TestCase):

    layer = PLONE_TYPESENSE_INTEGRATION_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        self.request = self.layer["request"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        # Views are registered for the add-on browser layer, which is only on
        # the request once the add-on is installed in a real site.
        alsoProvides(self.request, IPloneTypesenseLayer)


class TestViewsAreReachable(RegistrationTestBase):
    """Every URL README.md documents has to resolve to a view."""

    def _assert_view(self, name):
        view = queryMultiAdapter((self.portal, self.request), name=name)
        self.assertIsNotNone(view, f"@@{name} is not registered; the URL 404s.")
        return view

    def test_typesense_reindex_collection_is_registered(self):
        self._assert_view("typesense-reindex-collection")

    def test_typesense_sync_is_registered(self):
        self._assert_view("typesense-sync")

    def test_typesense_convert_is_registered(self):
        self._assert_view("typesense-convert")

    def test_typesense_scoped_search_key_is_registered(self):
        self._assert_view("typesense-scoped-search-key")

    def test_typesense_search_is_registered(self):
        self._assert_view("typesense-search")


class TestMaintenanceViewsRequireManagePortal(RegistrationTestBase):
    """A full site reindex must not be triggerable by any visitor."""

    def test_reindex_collection_is_not_anonymous(self):
        from AccessControl import Unauthorized

        from plone.app.testing import logout

        logout()
        view = queryMultiAdapter(
            (self.portal, self.request), name="typesense-reindex-collection"
        )
        # The view is protected: either it is not traversable at all for an
        # anonymous user, or calling it raises Unauthorized.
        if view is None:
            return
        with self.assertRaises((Unauthorized, AttributeError)):
            self.portal.restrictedTraverse("@@typesense-reindex-collection")


class TestCatalogPatchesAreLoaded(RegistrationTestBase):
    """patches/configure.zcml has to be included from the package."""

    def test_search_results_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_searchResults"))

    def test_unrestricted_search_results_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_unrestrictedSearchResults"))

    def test_uncatalog_object_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_uncatalog_object"))

    def test_catalog_object_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_catalog_object"))

    def test_catalog_rebuild_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_clearFindAndRebuild"))

    def test_catalog_clear_is_patched(self):
        catalog = api.portal.get_tool("portal_catalog")
        self.assertTrue(hasattr(catalog, "_old_manage_catalogClear"))


class TestWithoutConnector(RegistrationTestBase):
    """The patches of portal_catalog stay when a test layer removes the registrations."""

    def test_the_catalog_answers(self):
        registry = getGlobalSiteManager()
        connector = getUtility(ITypesenseConnector)
        registry.unregisterUtility(connector, ITypesenseConnector)
        self.addCleanup(registry.registerUtility, connector, ITypesenseConnector)
        catalog = api.portal.get_tool("portal_catalog")
        self.assertEqual(1, len(catalog(portal_type="Plone Site")))
        self.assertEqual(1, len(catalog.unrestrictedSearchResults(portal_type="Plone Site")))


class TestManagerUtility(RegistrationTestBase):
    """browser/search.py looks the manager up as a utility."""

    def test_manager_utility_is_registered(self):
        manager = getUtility(ITypesenseManager)
        self.assertIsNotNone(manager)

    def test_manager_exposes_the_attributes_its_callers_use(self):
        manager = getUtility(ITypesenseManager)
        for name in (
            "active",
            "enabled",
            "bulk_size",
            "highlight",
            "raise_search_exception",
        ):
            self.assertTrue(
                hasattr(manager, name),
                f"TypesenseManager.{name} is referenced but does not exist.",
            )


class TestRestApiServices(RegistrationTestBase):
    """services/configure.zcml has to be included from the package."""

    #: plone.restapi mangles the name it registers a service under.
    EXPECTED = {
        "GET_application_json_@typesense-info",
        "GET_application_json_@typesense-extractdata",
        "POST_application_json_@typesense-convert",
        "POST_application_json_@typesense-rebuild",
        "POST_application_json_@typesense-sync",
    }

    def test_all_rest_services_are_registered(self):
        from zope.component import getGlobalSiteManager

        registered = {r.name for r in getGlobalSiteManager().registeredAdapters()}
        missing = self.EXPECTED - registered
        self.assertEqual(
            set(),
            missing,
            "REST endpoints are not registered; services/configure.zcml is "
            f"not included from the package's configure.zcml: {sorted(missing)}",
        )


class TestUpgradeSteps(RegistrationTestBase):
    """The profile version and the registered upgrade steps must agree."""

    def test_profile_version_matches_the_upgrade_steps(self):
        setup = api.portal.get_tool("portal_setup")
        version = setup.getVersionForProfile("plone.typesense:default")
        self.assertEqual("4", version)

    def test_an_upgrade_step_leads_to_the_current_version(self):
        """A version bump without a step strands every existing site."""
        setup = api.portal.get_tool("portal_setup")
        version = setup.getVersionForProfile("plone.typesense:default")

        destinations = set()
        for entry in setup.listUpgrades("plone.typesense:default", show_old=True):
            for step in entry if isinstance(entry, list) else [entry]:
                destinations.update(step.get("dest") or ())

        self.assertIn(
            version,
            destinations,
            f"No registered upgrade step reaches profile version {version}, "
            "so existing sites can never get there.",
        )

    def test_upgrade_steps_are_registered(self):
        setup = api.portal.get_tool("portal_setup")
        steps = setup.listUpgrades("plone.typesense:default", show_old=True)
        self.assertTrue(
            steps,
            "No upgrade steps are registered for plone.typesense:default, so "
            "existing sites can never be migrated.",
        )

    def test_installed_profile_is_up_to_date(self):
        setup = api.portal.get_tool("portal_setup")
        self.assertEqual(
            "4", setup.getLastVersionForProfile("plone.typesense:default")[0]
        )


class TestControlPanelSettings(RegistrationTestBase):
    """Settings the code reads have to exist as registry records."""

    def test_raise_search_exception_record_exists(self):
        value = api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.raise_search_exception"
        )
        self.assertFalse(value)

    def test_search_api_key_record_exists(self):
        value = api.portal.get_registry_record(
            "plone.typesense.typesense_controlpanel.search_api_key"
        )
        self.assertEqual("", value)


class TestDeadModulesImport(unittest.TestCase):
    """The modules that used to fail at import must import cleanly."""

    def test_query_imports(self):
        from plone.typesense import query  # noqa: F401

    def test_mapping_imports(self):
        from plone.typesense import mapping  # noqa: F401

    def test_patches_imports(self):
        from plone.typesense import patches  # noqa: F401

    def test_result_imports(self):
        from plone.typesense import result  # noqa: F401

    def test_services_imports(self):
        from plone.typesense.services import typesense  # noqa: F401
