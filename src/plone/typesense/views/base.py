"""Shared behaviour for the Typesense maintenance views.

Each of them rebuilds or repairs the whole collection, so each is a state
changing operation behind a form: GET renders the form, POST does the work and
has to carry a CSRF token.
"""

from AccessControl import Unauthorized
from Products.Five.browser import BrowserView

from plone import api
from plone.typesense import _
from plone.typesense import log
from plone.typesense.errors import get_error_text
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from zope.component import getUtility


class MaintenanceView(BrowserView):
    """A form that triggers one bulk Typesense operation."""

    #: Set by ``__call__`` once the operation has run; the template renders it.
    results = None
    error = None

    def __call__(self):
        if self.request.get("REQUEST_METHOD", "GET").upper() == "POST":
            self._check_csrf()
            self.results = self._run()
        return self.index()

    def _check_csrf(self):
        authenticator = self.context.restrictedTraverse("@@authenticator")
        if not authenticator.verify():
            raise Unauthorized("Invalid CSRF token")

    @property
    def controlpanel_url(self):
        return f"{api.portal.get().absolute_url()}/@@typesense_controlpanel-controlpanel"

    @property
    def connector(self):
        return getUtility(ITypesenseConnector)

    @property
    def enabled(self):
        return bool(self.connector.enabled)

    def _run(self):
        """Do the work and return a result dict for the template."""
        raise NotImplementedError

    def _guarded(self, operation):
        """Run ``operation``, turning a failure into a message on the page."""
        if not self.enabled:
            self.error = _(
                "The Typesense integration is disabled. Enable it in the "
                "Typesense control panel first."
            )
            return None
        try:
            return operation()
        except Exception as exc:  # NOQA W0703
            log.error("Typesense maintenance operation failed: %s", type(exc).__name__)
            self.error = get_error_text(exc, self.request)
            return None
