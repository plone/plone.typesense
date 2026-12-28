"""Private fields in portal_catalog are a mistake that developers have to hear about."""

import json
from unittest import mock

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
from ZODB.POSException import ConflictError
from zope.component import adapter, getGlobalSiteManager, getMultiAdapter
from zope.event import notify
from zope.interface import implementer
from zope.processlifetime import DatabaseOpenedWithRoot

import transaction

from plone.typesense import maintenance
from plone.typesense.exposed_fields import ExposedPrivateFields, check_private_fields
from plone.typesense.global_utilities.typesense import TypesenseUnavailable
from plone.typesense.indexer_code import allow_private_fields
from plone.typesense.services.typesense import TypesenseConvert, TypesenseRebuild
from plone.typesense.tests.test_end_to_end_indexing import PREFIX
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

    def get_collections(self):
        return dict(self.server.aliases), sorted(self.server.collections)

    def test_every_other_way_to_rebuild_fails_and_keeps_the_collection(self):
        transaction.commit()
        setup = api.portal.get_tool("portal_setup")

        def upgrade():
            setup.setLastVersionForProfile(PROFILE, "3")
            setup.upgradeProfile(PROFILE)

        for repair in (maintenance.reindex_site, self.catalog.clearFindAndRebuild, upgrade):
            before = self.get_collections()
            records = len(self.indexes)
            with self.subTest(repair), self.assertRaises(ExposedPrivateFields):
                repair()
            self.assertEqual(before, self.get_collections())
            self.assertEqual(records, len(self.indexes))
            transaction.abort()

    def test_the_management_pages_and_services_tell_the_reason(self):
        transaction.commit()
        before = self.get_collections()
        request = self.request.clone()
        for name in ("typesense-convert", "typesense-reindex-collection"):
            view = getMultiAdapter((self.portal, request), name=name)
            with self.subTest(name):
                self.assertIsNone(view._run())
                self.assertIn("remove the index 'salary'", str(view.error))
        for service in (TypesenseConvert, TypesenseRebuild):
            with self.subTest(service):
                answer = service(self.portal, request).reply()
                self.assertIn("remove the index 'salary'", answer["error"]["message"])
        self.assertEqual(before, self.get_collections())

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


class TestAFieldBecomesPrivate(ExposedFieldsBase):
    """The way from a public field to a private one, on a site that is already searched."""

    def setUp(self):
        super().setUp()
        self.fti = api.portal.get_tool("portal_types")["person"]
        field = 'name="salary" type="zope.schema.TextLine"'
        marked = f'{field} indexer:searchable="true"'
        permission = '\n        security:read-permission="cmf.ReviewPortalContent"'
        self.private = self.fti.model_source
        self.private_but_searchable = self.private.replace(field, marked)
        self.assertIn(field + permission, self.private)
        self.fti.manage_changeProperties(
            model_source=self.private.replace(field + permission, marked)
        )
        registry = getGlobalSiteManager()
        registry.registerAdapter(income, name="income")
        self.addCleanup(registry.unregisterAdapter, income, name="income")
        for name in ("salary", "income"):
            self.indexes.addIndex(name, FieldIndex(name))
            self.catalog.addColumn(name)
        self.person.salary = "geheim93"
        self.person.reindexObject()
        self.flush()
        api.portal.set_registry_record(f"{PREFIX}.search_api_key", "search-key-12345")
        maintenance.rebuild()
        self.assertEqual("geheim93", self.document()["income"])
        self.assertIn("geheim93", " ".join(self.document()["SearchableText"]))
        self.assertEqual(200, self.get_key())

    def make_private(self):
        for name in ("salary", "income"):
            self.indexes.delIndex(name)
            self.catalog.delColumn(name)
        self.fti.manage_changeProperties(model_source=self.private)
        self.flush()

    def get_key(self):
        response = self.request.response
        response.setStatus(200)
        answer = json.loads(self.portal.restrictedTraverse("@@typesense-scoped-search-key")())
        self.assertEqual(response.getStatus() == 200, "key" in answer)
        return response.getStatus()

    def test_browsers_get_no_key_until_the_values_are_gone(self):
        self.fti.manage_changeProperties(model_source=self.private_but_searchable)
        self.flush()
        self.assertEqual(503, self.get_key())

        with self.assertRaises(ExposedPrivateFields):
            maintenance.rebuild()
        self.assertEqual("geheim93", self.document()["income"])
        self.assertEqual(503, self.get_key())

        self.make_private()
        with (
            mock.patch.object(self.connector, "index", side_effect=TypesenseUnavailable()),
            self.assertRaises(TypesenseUnavailable),
        ):
            maintenance.rebuild()
        transaction.abort()
        self.assertEqual(503, self.get_key())

        maintenance.rebuild()
        self.assertEqual(200, self.get_key())
        self.assertNotIn("geheim93", json.dumps(self.server.all_documents()))
        self.assertIn("salary", self.document()["private_fields"])

    def test_the_catalog_forgets_the_values_as_well(self):
        self.make_private()
        self.assertEqual(1, len(self.catalog(SearchableText="jane")))
        self.catalog.clearFindAndRebuild()
        self.flush()
        (brain,) = self.catalog(getId="jane")
        self.assertFalse({"salary", "income"} & {*brain.__record_schema__})
        self.assertEqual([], [*self.catalog._old_searchResults(SearchableText="geheim93")])
        self.assertEqual(200, self.get_key())

    def test_a_collection_of_an_older_version(self):
        del self.catalog._typesense_private_fields
        self.assertEqual(503, self.get_key())
        maintenance.rebuild()
        self.assertEqual(200, self.get_key())

    def test_a_conflict_during_the_rebuild(self):
        commit, calls = transaction.commit, []

        def fail_once():
            calls.append(1)
            if len(calls) == 2:
                raise ConflictError()
            commit()

        del self.catalog._typesense_private_fields
        commit()
        with mock.patch("plone.typesense.maintenance.transaction.commit", fail_once):
            maintenance.rebuild()
        self.flush()
        self.assertEqual(200, self.get_key())
