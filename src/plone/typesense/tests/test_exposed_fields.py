"""Private fields in portal_catalog are a mistake that developers have to hear about."""

from plone import api
from plone.app.testing import applyProfile
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from Products.PluginIndexes.KeywordIndex.KeywordIndex import KeywordIndex
from zope.event import notify
from zope.processlifetime import DatabaseOpenedWithRoot

import transaction

from plone.typesense import maintenance
from plone.typesense.exposed_fields import ExposedPrivateFields, check_private_fields
from plone.typesense.tests.test_read_permissions import MODEL, PersonBase

PROFILE = "plone.typesense:default"


class ExposedFieldsBase(PersonBase):
    """A site whose catalog has none of the private fields yet."""

    def setUp(self):
        super().setUp()
        self.indexes = self.catalog._catalog
        self.indexes.delIndex("salary")
        fti = api.portal.get_tool("portal_types")["person"]
        fti.manage_changeProperties(
            model_source=MODEL.replace(' indexer:searchable="true"', ""),
            behaviors=("plone.basic", "plone.textindexer"),
        )

    def tearDown(self):
        # The base class removes the index "salary" and needs the settings.
        transaction.abort()
        if "salary" not in self.indexes.indexes:
            self.indexes.addIndex("salary", FieldIndex("salary"))
            transaction.commit()
        super().tearDown()

    def get_message(self):
        with self.assertRaises(ExposedPrivateFields) as caught:
            check_private_fields()
        return str(caught.exception)


class TestCheck(ExposedFieldsBase):
    def test_a_catalog_without_private_fields_is_fine(self):
        check_private_fields()

    def test_an_index_is_refused(self):
        self.indexes.addIndex("salary", FieldIndex("salary"))
        message = self.get_message()
        self.assertIn(
            "- 'salary' of the content type 'person' (cmf.ReviewPortalContent): "
            "remove the index 'salary'\n",
            message,
        )
        self.assertIn("docs/browser-search.md", message)
        self.assertNotIn("grade", message)

    def test_an_index_with_another_name_is_refused(self):
        index = KeywordIndex("income", extra={"indexed_attrs": "motto,salary"})
        self.indexes.addIndex("income", index)
        self.assertIn("remove the index 'income'", self.get_message())

    def test_a_metadata_column_is_refused(self):
        self.catalog.addColumn("salary")
        self.assertIn("remove the metadata column 'salary'", self.get_message())

    def test_a_searchable_field_is_refused(self):
        fti = api.portal.get_tool("portal_types")["person"]
        fti.manage_changeProperties(model_source=MODEL)
        message = self.get_message()
        for name in ("grade", "salary"):
            self.assertIn(f"- '{name}' of the content type 'person'", message)
        self.assertIn("do not mark it as searchable", message)
        self.assertNotIn("motto", message)
        # Without the behavior nothing reads the mark.
        fti.manage_changeProperties(behaviors=("plone.basic",))
        check_private_fields()

    def test_public_fields_are_fine(self):
        self.indexes.addIndex("motto", FieldIndex("motto"))
        self.catalog.addColumn("motto")
        check_private_fields()


class TestWhenItIsChecked(ExposedFieldsBase):
    def setUp(self):
        super().setUp()
        self.indexes.addIndex("salary", FieldIndex("salary"))

    def test_the_import_of_a_profile_fails(self):
        with self.assertRaises(ExposedPrivateFields):
            applyProfile(self.portal, PROFILE)
        self.indexes.delIndex("salary")
        applyProfile(self.portal, PROFILE)

    def test_a_single_import_step_fails(self):
        setup = api.portal.get_tool("portal_setup")
        with self.assertRaises(ExposedPrivateFields):
            setup.runImportStepFromProfile(f"profile-{PROFILE}", "browserlayer")

    def test_a_rebuild_fails_and_keeps_the_collection(self):
        before = self.connector.get_client().collections.retrieve()
        with self.assertRaises(ExposedPrivateFields):
            maintenance.rebuild(self.connector)
        self.assertEqual(before, self.connector.get_client().collections.retrieve())

    def test_this_package_can_be_uninstalled(self):
        applyProfile(self.portal, "plone.typesense:uninstall")
        self.assertIn("salary", self.indexes.indexes)
        # From now on, other profiles do not have to follow the rule either.
        applyProfile(self.portal, "plone.app.dexterity:default")

    def test_the_start_of_zope_logs_an_error(self):
        transaction.commit()
        with self.assertLogs("plone.typesense", "ERROR") as logs:
            self._start()
        (line,) = logs.output
        self.assertIn("/plone: portal_catalog must not have private fields", line)
        self.assertIn("remove the index 'salary'", line)

    def test_the_start_of_zope_is_silent_without_a_mistake(self):
        self.indexes.delIndex("salary")
        transaction.commit()
        with self.assertNoLogs("plone.typesense", "ERROR"):
            self._start()

    def _start(self):
        notify(DatabaseOpenedWithRoot(self.portal._p_jar.db()))
