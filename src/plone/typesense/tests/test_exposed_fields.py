"""Private fields in portal_catalog are a mistake that developers have to hear about."""

from Acquisition import aq_base
from plone import api
from plone.app.contenttypes.interfaces import IImage
from plone.app.dexterity.textindexer.interfaces import IDynamicTextIndexExtender
from plone.app.testing import applyProfile
from plone.dexterity.content import Item
from plone.dexterity.interfaces import IDexterityContent
from plone.indexer import indexer
from plone.indexer.interfaces import IIndexer
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from Products.PluginIndexes.KeywordIndex.KeywordIndex import KeywordIndex
from Products.ZCatalog.interfaces import IZCatalog
from zope.component import adapter, getGlobalSiteManager
from zope.event import notify
from zope.interface import implementer
from zope.processlifetime import DatabaseOpenedWithRoot

import transaction

from plone.typesense import maintenance
from plone.typesense.exposed_fields import ExposedPrivateFields, check_private_fields
from plone.typesense.indexer_code import allow_private_fields
from plone.typesense.tests.test_read_permissions import MODEL, IAudit, PersonBase

PROFILE = "plone.typesense:default"
MODEL_OF_ONE_FIELD = """<model xmlns="http://namespaces.plone.org/supermodel/schema"
    xmlns:security="http://namespaces.plone.org/supermodel/security">
  <schema><field name="{}" type="zope.schema.TextLine"
      security:read-permission="cmf.ReviewPortalContent"><title>Private</title></field></schema>
</model>"""


@indexer(IDexterityContent)
def income(obj):
    return aq_base(obj).salary


@indexer(IImage)
def income_of_images(obj):
    return obj.salary


@indexer(IDexterityContent)
def no_income(obj):
    return "unknown"


@indexer(IDexterityContent)
@allow_private_fields("salary")
def has_salary(obj):
    return bool(obj.salary)


@indexer(IDexterityContent)
@allow_private_fields("salary")
def has_salary_and_grade(obj):
    return bool(obj.salary and obj.grade)


class Person(Item):
    def income(self):
        return self.salary


@implementer(IDynamicTextIndexExtender)
@adapter(IDexterityContent)
class TextOfPerson:
    def __init__(self, context):
        self.context = context

    def __call__(self):
        return self.context.salary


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
    def test_a_behavior_without_a_form(self):
        fti = api.portal.get_tool("portal_types")["person"]
        fti.manage_changeProperties(behaviors=(*fti.behaviors, IAudit.__identifier__))
        check_private_fields()
        self.indexes.addIndex("audit", FieldIndex("audit"))
        self.assertIn("'audit' of the content type 'person'", self.get_message())
        self.indexes.delIndex("audit")

    def test_a_catalog_without_private_fields_is_fine(self):
        check_private_fields()

    def test_the_indexers_of_plone_are_no_false_alarm(self):
        fti = api.portal.get_tool("portal_types")["person"]
        for name in ("name", "email", "phone", "date", "value", "number", "status", "context"):
            with self.subTest(name):
                fti.manage_changeProperties(model_source=MODEL_OF_ONE_FIELD.format(name))
                check_private_fields()
        # Plone shows an icon for each item with an image.
        fti.manage_changeProperties(model_source=MODEL_OF_ONE_FIELD.format("image"))
        self.assertIn("indexers.getIcon for 'getIcon'", self.get_message())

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


class TestIndexers(ExposedFieldsBase):
    """Indexers that read a private field for an index with another name."""

    def setUp(self):
        super().setUp()
        self.indexes.addIndex("income", FieldIndex("income"))

    def register(self, factory, name="income", **options):
        registry = getGlobalSiteManager()
        registry.registerAdapter(factory, name=name, **options)
        self.addCleanup(registry.unregisterAdapter, factory, name=name, **options)

    def test_an_indexer_is_refused(self):
        self.register(income)
        message = self.get_message()
        path = "plone.typesense.tests.test_exposed_fields.income"
        self.assertIn(f"Content): do not read it in {path} for 'income'\n", message)
        self.assertIn("allow_private_fields", message)
        self.assertNotIn("'grade'", message)

    def test_an_indexer_of_a_metadata_column_is_refused(self):
        self.indexes.delIndex("income")
        self.register(income)
        check_private_fields()
        self.catalog.addColumn("income")
        self.assertIn("for 'income'", self.get_message())

    def test_an_indexer_of_other_content_is_fine(self):
        self.register(income_of_images)
        check_private_fields()

    def test_the_more_specific_indexer_counts(self):
        self.register(income)
        registry = getGlobalSiteManager()
        person = api.portal.get_tool("portal_types")["person"].lookupSchema()
        options = {"required": (person, IZCatalog), "provided": IIndexer, "name": "income"}
        registry.registerAdapter(no_income, **options)
        self.addCleanup(registry.unregisterAdapter, no_income, **options)
        check_private_fields()

    def test_a_method_of_the_content_class_is_refused(self):
        fti = api.portal.get_tool("portal_types")["person"]
        fti.manage_changeProperties(klass=f"{Person.__module__}.{Person.__name__}")
        self.assertIn("test_exposed_fields.Person.income for 'income'", self.get_message())

    def test_an_extender_of_the_text_is_refused(self):
        self.register(TextOfPerson, name="person")
        self.assertIn("TextOfPerson for 'SearchableText'", self.get_message())
        fti = api.portal.get_tool("portal_types")["person"]
        fti.manage_changeProperties(behaviors=("plone.basic",))
        check_private_fields()

    def test_only_the_declared_fields_are_allowed(self):
        self.register(has_salary)
        check_private_fields()
        self.register(has_salary_and_grade, name="Type")
        message = self.get_message()
        self.assertIn("- 'grade' of the content type 'person'", message)
        self.assertNotIn("- 'salary'", message)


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
