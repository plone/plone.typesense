"""The control panel for the settings of plone.typesense."""

from Products.statusmessages.interfaces import IStatusMessage
from z3c.form import button
from zExceptions import InternalError
from ZODB.POSException import ConflictError
from zope.component import adapter, getUtility
from zope.interface import Interface, implementer

from plone import api
from plone.app.registry.browser.controlpanel import ControlPanelFormWrapper, RegistryEditForm
from plone.restapi.controlpanels import RegistryConfigletPanel
from plone.restapi.deserializer.controlpanels import ControlpanelDeserializeFromJson
from plone.restapi.interfaces import IDeserializeFromJson
from plone.typesense import _, log, maintenance
from plone.typesense.controlpanels.typesense_controlpanel.controlpanel import ITypesenseControlpanel
from plone.typesense.errors import get_error_text
from plone.typesense.global_utilities.typesense import ITypesenseConnector
from plone.typesense.interfaces import IPloneTypesenseLayer
from plone.typesense.replacement import restore_indexes
from plone.typesense.utils import REGISTRY_PREFIX
from plone.z3cform import layout


def _collection_settings():
    names = ("enabled", "ts_schema")
    return {name: api.portal.get_registry_record(f"{REGISTRY_PREFIX}.{name}") for name in names}


def _follow_settings(before):
    """Do what a change of the settings requires, and return the result of a rebuild."""
    after = _collection_settings()
    if before["enabled"] and not after["enabled"]:
        restore_indexes()
    elif after["enabled"] and before != after:
        # Replaced indexes find nothing in a new or empty collection.
        return maintenance.rebuild()
    return None


class TypesenseControlpanel(RegistryEditForm):
    schema = ITypesenseControlpanel
    schema_prefix = REGISTRY_PREFIX
    label = _("Typesense Controlpanel")

    @button.buttonAndHandler(_("Save"), name=None)
    def handleSave(self, action):
        self.save()

    def save(self):
        data, errors = self.extractData()

        if errors:
            self.status = self.formErrorsMessage
            return False
        before = _collection_settings()
        self.applyChanges(data)
        self._report(lambda: _follow_settings(before))
        return True

    def _report(self, rebuild):
        """Rebuild the collection if necessary, and tell how it went."""
        try:
            result = rebuild()
            if result is None:
                return
        except Exception as error:
            log.error("Could not rebuild the Typesense collection")
            text = get_error_text(error, self.request)
            self._show(_("Typesense error: ${error}", mapping={"error": text}), "error")
        else:
            message = _(
                "Typesense has ${indexed} of ${count} documents.",
                mapping={"indexed": result["indexed"], "count": result["catalog_count"]},
            )
            self._show(message, "warning" if result["failed"] else "info")

    def _show(self, message, kind):
        IStatusMessage(self.request).addStatusMessage(message, kind)

    @button.buttonAndHandler(_("Cancel"), name="cancel")
    def handleCancel(self, action):
        super().handleCancel(self, action)

    @button.buttonAndHandler(_("test connection"), name="test_connection")
    def handle_test_connection(self, action):
        try:
            connector = getUtility(ITypesenseConnector)
            connector.test_connection()
            healthy = connector.get_client().operations.is_healthy()
        except Exception as error:
            text = get_error_text(error, self.request)
            self._show(_("Typesense error: ${error}", mapping={"error": text}), "error")
        else:
            if healthy:
                self._show(_("Connection success, Typesense is healthy."), "info")
            else:
                self._show(_("Typesense answers, but it is not healthy."), "warning")
        self.request.response.redirect(self.request.getURL())

    @button.buttonAndHandler(_("clear and rebuild"), name="clear_and_rebuild")
    def handle_clear_and_rebuild(self, action):
        self._report(maintenance.rebuild)
        self.request.response.redirect(self.request.getURL())

    @button.buttonAndHandler(_("choose indexes"), name="indexes")
    def handle_indexes(self, action):
        self.request.response.redirect(f"{self.context.absolute_url()}/@@typesense-indexes")


TypesenseControlpanelView = layout.wrap_form(
    TypesenseControlpanel, ControlPanelFormWrapper
)


@adapter(Interface, IPloneTypesenseLayer)
class TypesenseControlpanelConfigletPanel(RegistryConfigletPanel):
    """Control Panel endpoint"""

    schema = ITypesenseControlpanel
    configlet_id = "typesense_controlpanel-controlpanel"
    configlet_category_id = "Products"
    title = _("Typesense Controlpanel")
    group = ""
    schema_prefix = REGISTRY_PREFIX


@implementer(IDeserializeFromJson)
@adapter(TypesenseControlpanelConfigletPanel)
class SettingsDeserializer(ControlpanelDeserializeFromJson):
    """Changes the settings through ``@controlpanels`` with the same effect as the form."""

    def __call__(self, mask_validation_errors=True):
        before = _collection_settings()
        super().__call__(mask_validation_errors)
        try:
            _follow_settings(before)
        except ConflictError:
            raise
        except Exception as error:
            raise InternalError(get_error_text(error, self.request)) from None
