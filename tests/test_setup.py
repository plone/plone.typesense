"""Test plone.typesense installation."""

import pytest


PACKAGE_NAME = "plone.typesense"


class TestSetup:
    """Test installation and setup."""

    @pytest.fixture(autouse=True)
    def _setup(self, portal):
        self.portal = portal

    def test_addon_installed(self, installer):
        """Test addon is installed."""
        assert installer.is_product_installed(PACKAGE_NAME)

    def test_browserlayer(self, browser_layers):
        """Test browserlayer is registered."""
        from plone.typesense.interfaces import IPloneTypesenseLayer

        assert IPloneTypesenseLayer in browser_layers


class TestUninstall:
    """Test uninstallation."""

    @pytest.fixture(autouse=True)
    def _uninstalled(self, portal, installer):
        installer.uninstall_product(PACKAGE_NAME)

    def test_addon_uninstalled(self, installer):
        """Test addon is uninstalled."""
        assert not installer.is_product_installed(PACKAGE_NAME)
