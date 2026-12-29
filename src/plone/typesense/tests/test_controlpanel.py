"""Changing the settings must not leave Plone without search results."""

from lxml.html import fromstring
from Products.statusmessages.interfaces import IStatusMessage

from plone import api
from plone.typesense.catalogindex import replaced_indexes
from plone.typesense.controlpanels.typesense_controlpanel.form import TypesenseControlpanel
from plone.typesense.replacement import replace_indexes
from plone.typesense.tests.test_end_to_end_indexing import PREFIX
from plone.typesense.tests.test_maintenance import MaintenanceBase


class ControlPanelBase(MaintenanceBase):
    def setUp(self):
        super().setUp()
        self.catalog = api.portal.get_tool("portal_catalog")
        self.make_content(count=2)

    def submit(self, button="Save", **changes):
        """Submit the form with the current settings and some changes, return the messages."""
        form = TypesenseControlpanel(self.portal, self.request)
        form.update()
        for name, widget in form.widgets.items():
            if name in changes:
                self.request.form[widget.name] = changes[name]
            elif widget.value not in (None, []):
                self.request.form[widget.name] = widget.value
        self.request.form["form.widgets.enabled"] = changes.get("enabled", ["selected"])
        action = {"Save": "save"}.get(button, button)
        self.request.form[f"form.buttons.{action}"] = button
        self.request.environ["REQUEST_METHOD"] = self.request.method = "POST"
        form = TypesenseControlpanel(self.portal, self.request)
        form.update()
        self.assertEqual((), form.widgets.errors)
        return [message.message for message in IStatusMessage(self.request).show()]

    def found(self):
        return sorted(brain.getId for brain in self.catalog(Title="item"))


class TestControlPanel(ControlPanelBase):
    def test_another_collection_gets_filled(self):
        replace_indexes(["Title"])
        self.submit(collection="other")
        self.assertEqual("other", api.portal.get_registry_record(f"{PREFIX}.collection"))
        self.assertEqual(["item-0", "item-1"], self.found())

    def test_a_changed_schema_keeps_the_documents(self):
        replace_indexes(["Title"])
        self.submit(ts_schema='{"fields": [{"name": "Title", "type": "string", "stem": true}]}')
        self.assertEqual(["item-0", "item-1"], self.found())

    def test_other_settings_do_not_rebuild(self):
        collection = self.server.resolve("content")
        self.submit(bulk_size="17")
        self.assertEqual(17, api.portal.get_registry_record(f"{PREFIX}.bulk_size"))
        self.assertEqual(collection, self.server.resolve("content"))

    def test_switching_off_brings_the_indexes_back(self):
        replace_indexes(["Title"])
        self.submit(enabled=[])
        self.assertFalse(api.portal.get_registry_record(f"{PREFIX}.enabled"))
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertEqual(["item-0", "item-1"], self.found())

    def test_the_rebuild_button(self):
        self.server.documents[self.server.resolve("content")].clear()
        messages = self.submit("clear_and_rebuild")
        self.assertIn("Typesense has 3 of 3 documents.", messages)
        self.assertEqual(3, len(self.server.all_documents()))

    def test_the_connection_test(self):
        messages = self.submit("test_connection")
        self.assertIn("Connection success, Typesense is healthy.", messages)

    def test_a_failed_connection_test(self):
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        messages = self.submit("test_connection")
        self.assertTrue(any(message.startswith("Typesense error") for message in messages))


class TestIndexesView(ControlPanelBase):
    def indexes(self):
        view = self.portal.restrictedTraverse("@@typesense-indexes")
        return {index["name"]: index for index in view.indexes()}

    def test_the_page_lists_all_indexes(self):
        html = self.portal.restrictedTraverse("@@typesense-indexes")()
        self.assertIn('id="index-SearchableText"', html)
        self.assertNotIn('id="index-getObjPositionInParent"', html)
        self.assertEqual("ZCTextIndex", self.indexes()["Title"]["type"])

    def test_moving_and_bringing_back(self):
        self.request.form.update(names=["Title", "Subject"], replace="1")
        self.post("typesense-reindex-collection")
        view = self.post("typesense-indexes")
        self.assertIsNone(view.error)
        self.assertEqual({"replaced": ["Subject", "Title"]}, view.results)
        self.assertTrue(self.indexes()["Title"]["is_replaced"])
        self.assertEqual(["item-0", "item-1"], self.found())

        del self.request.form["replace"]
        self.request.form.update(names=["Title"], restore="1")
        self.assertEqual({"restored": ["Title"]}, self.post("typesense-indexes").results)
        self.assertEqual({"Subject"}, replaced_indexes(self.catalog))

    def test_the_permissions_stay_in_the_catalog(self):
        names = ["UID", "path", "allowedRolesAndUsers", "effectiveRange"]
        self.request.form.update(names=names, replace="1")
        self.assertEqual({"replaced": []}, self.post("typesense-indexes").results)
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertFalse(any(self.indexes()[name]["is_selectable"] for name in names))

    def test_missing_documents_are_reported(self):
        self.server.documents[self.server.resolve("content")].clear()
        self.request.form.update(names=["Title"], replace="1")
        self.assertIn("lacks 3 documents", self.post("typesense-indexes").error)
        self.assertEqual(set(), replaced_indexes(self.catalog))


class TestBackLinks(ControlPanelBase):
    def test_every_page_links_back_to_the_control_panel(self):
        for name in (
            "typesense-indexes",
            "typesense-sync",
            "typesense-convert",
            "typesense-reindex-collection",
        ):
            with self.subTest(view=name):
                page = fromstring(self.portal.restrictedTraverse(f"@@{name}")())
                links = page.xpath("//a[contains(@class, 'link-parent')]/@href")
                self.assertEqual(
                    [f"{self.portal.absolute_url()}/@@typesense_controlpanel-controlpanel"], links
                )
