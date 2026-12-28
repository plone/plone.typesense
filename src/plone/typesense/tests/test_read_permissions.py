"""Fields with a read permission must not reach Typesense."""

from Acquisition import aq_base
from plone import api
from plone.app.dexterity.textindexer import searchable
from plone.app.testing import TEST_USER_ID, TEST_USER_NAME, login, logout, setRoles
from plone.autoform import directives
from plone.autoform.interfaces import IFormFieldProvider
from plone.behavior.annotation import AnnotationStorage
from plone.behavior.factory import BehaviorAdapterFactory
from plone.behavior.interfaces import IBehavior
from plone.behavior.registration import BehaviorRegistration
from plone.dexterity.fti import DexterityFTI
from plone.dexterity.interfaces import IDexterityContent
from plone.indexer import indexer
from plone.supermodel import model
from plone.uuid.interfaces import IUUID
from Products.PluginIndexes.FieldIndex.FieldIndex import FieldIndex
from zope import schema
from zope.component import getGlobalSiteManager, getUtility
from zope.interface import implementer, provider

import json
from types import SimpleNamespace
from unittest import mock

from plone.typesense.indexer_code import allow_private_fields
from plone.typesense.indexes import exact_key, sort_key
from plone.typesense.interfaces import ITypesenseSearchIndexQueueProcessor
from plone.typesense.mapping import MappingAdapter
from plone.typesense.read_permissions import get_restricted_names, without_restricted_fields
from plone.typesense.replacement import replace_indexes
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase

MODEL = """<model xmlns="http://namespaces.plone.org/supermodel/schema"
    xmlns:security="http://namespaces.plone.org/supermodel/security"
    xmlns:indexer="http://namespaces.plone.org/supermodel/indexer">
  <schema>
    <field name="motto" type="zope.schema.TextLine" indexer:searchable="true"
        security:read-permission="zope2.View"><title>Motto</title></field>
    <field name="salary" type="zope.schema.TextLine" indexer:searchable="true"
        security:read-permission="cmf.ReviewPortalContent">
      <title>Salary</title><required>False</required></field>
    <field name="grade" type="zope.schema.TextLine" indexer:searchable="true"
        security:read-permission="cmf.ReviewPortalContent">
      <title>Grade</title><default>ordinary</default></field>
  </schema>
</model>"""


@provider(IFormFieldProvider)
class INotes(model.Schema):
    directives.read_permission(notes="cmf.ReviewPortalContent")
    searchable("notes")
    notes = schema.TextLine(title="Notes", required=False)


@provider(IFormFieldProvider)
class IRemarks(model.Schema):
    directives.read_permission(remarks="cmf.ReviewPortalContent")
    searchable("remarks")
    remarks = schema.TextLine(title="Remarks", required=False)


@implementer(IRemarks)
class Remarks:
    """Keeps its value under a name that nobody can derive from the schema."""

    def __init__(self, context):
        self.context = context

    @property
    def remarks(self):
        return getattr(self.context, "_own_remarks", None)


class IAudit(model.Schema):
    """Forms do not show this behavior, because it is no IFormFieldProvider."""

    directives.read_permission(audit="cmf.ReviewPortalContent")
    audit = schema.TextLine(title="Audit", required=False)


@indexer(IDexterityContent)
def read_remarks(obj):
    return IRemarks(obj).remarks


@indexer(IDexterityContent)
def read_audit(obj):
    return IAudit(obj).audit


def _describe(obj):
    has_salary, has_notes = getattr(obj, "salary", None), INotes(obj, None)
    return f"salary: {bool(has_salary)}, notes: {bool(has_notes and has_notes.notes)}"


@indexer(IDexterityContent)
@allow_private_fields("salary")
def describe_salary(obj):
    return _describe(obj)


@indexer(IDexterityContent)
def describe_secretly(obj):
    return _describe(obj)


class PersonBase(TypesenseEndToEndBase):
    """A site with a person who has private fields in attributes and annotations."""

    def setUp(self):
        super().setUp()
        registry = getGlobalSiteManager()
        for interface, factory in (
            (INotes, AnnotationStorage(INotes)),
            (IRemarks, Remarks),
            (IAudit, AnnotationStorage(IAudit)),
        ):
            behavior = BehaviorRegistration(interface.__name__, "", interface, None, factory)
            utility = {"provided": IBehavior, "name": interface.__identifier__}
            registry.registerUtility(behavior, **utility)
            self.addCleanup(registry.unregisterUtility, behavior, **utility)
            adapter = {"required": (IDexterityContent,), "provided": interface}
            registry.registerAdapter(BehaviorAdapterFactory(behavior), **adapter)
            self.addCleanup(registry.unregisterAdapter, **adapter)

        behaviors = ("plone.basic", "plone.textindexer", "plone.namefromtitle")
        fti = DexterityFTI(
            "person",
            model_source=MODEL,
            klass="plone.dexterity.content.Container",
            behaviors=(
                *behaviors, INotes.__identifier__, IRemarks.__identifier__, IAudit.__identifier__
            ),
        )
        types = api.portal.get_tool("portal_types")
        types._setObject("person", fti)
        self.addCleanup(self._remove, types)
        self.catalog = api.portal.get_tool("portal_catalog")
        self.catalog._catalog.addIndex("salary", FieldIndex("salary"))
        self.addCleanup(lambda: self.catalog.delIndex("salary"))
        self.connector.clear()

        self.person = api.content.create(
            self.portal, "person", id="jane", title="Jane", motto="carpe", salary="geheim93"
        )
        INotes(self.person).notes = "vertraulich"
        self.person.reindexObject()
        self.flush()

    def document(self):
        return self.server.document_by_id(IUUID(self.person))

    def add_indexer(self, factory, name, add_index=True):
        """Register an indexer, together with a FieldIndex of the same name."""
        registry = getGlobalSiteManager()
        registry.registerAdapter(factory, name=name)
        self.addCleanup(registry.unregisterAdapter, factory, name=name)
        if add_index:
            self.catalog._catalog.addIndex(name, FieldIndex(name))
            self.addCleanup(self.catalog.delIndex, name)

    def _remove(self, types):
        login(self.portal, TEST_USER_NAME)
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        api.content.delete(self.portal["jane"])
        del types["person"]
        self.flush()


class TestReadPermissions(PersonBase):
    def test_the_values_are_not_sent(self):
        sent = json.dumps(self.document())
        self.assertIn("carpe", sent)
        for value in ("geheim93", "vertraulich"):
            self.assertNotIn(value, sent)

    def test_a_document_names_its_private_fields(self):
        names = ["audit", "grade", "notes", "remarks", "salary"]
        self.assertEqual(names, self.document()["private_fields"])
        self.person.reindexObject(idxs=["Title"])
        self.flush()
        self.assertEqual(names, self.document()["private_fields"])
        page = api.content.create(self.portal, "Document", id="page", title="Page")
        self.flush()
        self.assertNotIn("private_fields", self.server.document_by_id(IUUID(page)))

    def test_a_changed_value_is_not_sent(self):
        self.person.salary = "geheim94"
        for names in (["salary"], ["SearchableText"], ["SearchableText", "salary"], []):
            self.person.reindexObject(idxs=names)
            self.flush()
        sent = json.dumps([self.document(), self.server.requests], default=str)
        self.assertNotIn("geheim9", sent)

    def test_the_content_does_not_change(self):
        self.person._p_deactivate()
        public, is_complete = without_restricted_fields(self.person)
        self.assertTrue(is_complete)
        self.assertIsNone(public.salary)
        self.assertFalse(self.person._p_changed)
        self.assertEqual("geheim93", self.person.salary)
        self.assertIsNone(INotes(public).notes)
        self.assertEqual("vertraulich", INotes(self.person).notes)

    def test_all_other_values_are_the_same(self):
        processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
        person = processor.get_data(None, obj=self.person)
        self.person.salary = None
        INotes(self.person).notes = None
        self.assertEqual(processor.get_data(None, obj=self.person), person)
        self.assertEqual(IUUID(self.person), person["UID"])
        self.assertEqual("/plone/jane", person["path"])
        self.assertIn("getObjPositionInParent", person)

    def test_a_default_is_no_secret(self):
        self.assertIn("ordinary", " ".join(self.document()["SearchableText"]))

    def test_no_text_is_sent_if_a_value_cannot_be_removed(self):
        self.person._own_remarks = "unerreichbar"
        with self.assertLogs("plone.typesense", "WARNING") as logs:
            self.person.reindexObject(idxs=["SearchableText"])
            self.flush()
        self.assertIn("IRemarks.remarks", "".join(logs.output))
        document = self.document()
        self.assertEqual(["jane Jane"], [" ".join(document["SearchableText"][0].split())])
        self.assertEqual("person", document["portal_type"])

    def assert_not_sent(self, *values):
        """Look for the values, and for what the filters and the sorting make of them."""
        sent = json.dumps([self.document(), self.server.requests], default=str)
        for value in values:
            for trace in (value, str(exact_key(value)), sort_key(value)):
                self.assertNotIn(trace, sent)

    def test_no_index_gets_a_value_that_cannot_be_removed(self):
        self.add_indexer(read_remarks, "opinion")
        self.connector.clear()
        fields = ("opinion", "exact_opinion", "sort_opinion")
        for value in ("unerreichbar", 0, False, 7):
            for names in ([], ["opinion"], ["opinion", "SearchableText"]):
                with self.subTest(value=value, names=names):
                    # An older version has sent them.
                    old = {"opinion": "alt", "exact_opinion": [1], "sort_opinion": "s61"}
                    self.person._own_remarks = None
                    self.person.reindexObject()
                    self.flush()
                    self.connector.update([{"id": IUUID(self.person), **old}])
                    self.server.requests.clear()
                    self.person._own_remarks = value
                    with self.assertLogs("plone.typesense", "WARNING"):
                        self.person.reindexObject(idxs=names)
                        self.flush()
                    self.assertFalse({*fields} & {*self.document()})
                    self.assertEqual("Jane", self.document()["Title"])
                    if value == "unerreichbar":
                        self.assert_not_sent(value)

    def test_a_second_copy_of_a_value_is_found(self):
        self.add_indexer(read_remarks, "opinion")
        self.person.remarks = "sichtbar"
        self.person._own_remarks = "unerreichbar"
        with self.assertLogs("plone.typesense", "WARNING"):
            self.person.reindexObject()
            self.flush()
        self.assert_not_sent("unerreichbar", "sichtbar")

    def test_a_behavior_that_does_not_tell_its_value(self):
        self.add_indexer(describe_secretly, "band")
        person = aq_base(self.person)

        def fail_for_copies(remarks):
            if aq_base(remarks.context) is not person:
                raise RuntimeError("No remarks")

        with (
            mock.patch.object(Remarks, "remarks", property(fail_for_copies)),
            self.assertLogs("plone.typesense", "WARNING"),
        ):
            self.person.reindexObject()
            self.flush()
        self.assertNotIn("band", self.document())
        self.assertEqual("Jane", self.document()["Title"])

    def test_an_indexer_can_replace_a_field_of_plone(self):
        self.add_indexer(read_remarks, "Title", add_index=False)
        self.person._own_remarks = "unerreichbar"
        with self.assertLogs("plone.typesense", "WARNING"):
            self.person.reindexObject()
            self.flush()
        self.assertNotIn("Title", self.document())
        self.assert_not_sent("unerreichbar")

    def test_a_behavior_without_a_form(self):
        self.add_indexer(read_audit, "finding")
        self.connector.clear()
        IAudit(self.person).audit = "beanstandet"
        for names in ([], ["finding"]):
            self.person.reindexObject(idxs=names)
            self.flush()
        self.assertEqual("beanstandet", IAudit(self.person).audit)
        self.assertNotIn("finding", self.document())
        self.assert_not_sent("beanstandet")

    def test_a_partial_update_removes_a_field_that_is_private_now(self):
        self.connector.update([{"id": IUUID(self.person), "exact_salary": [1], "salary": "alt"}])
        self.person.reindexObject(idxs=["salary"])
        self.flush()
        self.assertFalse({"salary", "exact_salary"} & {*self.document()})

    def test_the_catalog_answers_queries_for_the_field(self):
        replace_indexes(["SearchableText"])
        self.assertIn("salary", get_restricted_names())
        for query in (
            {"salary": "geheim93"},
            {"salary": "geheim93", "SearchableText": "carpe"},
            {"SearchableText": "carpe", "sort_on": "salary"},
        ):
            found = [brain.getId for brain in self.catalog(**query)]
            self.assertEqual(["jane"], found, query)
        self.assertEqual(0, len(self.catalog(salary="other", SearchableText="carpe")))
        self.assertEqual(0, len(self.catalog(SearchableText="geheim93")))

    def test_an_indexer_can_be_allowed_to_read_a_field(self):
        self.add_indexer(describe_salary, "has_salary")
        self.add_indexer(describe_secretly, "band")
        self.connector.clear()
        self.person.reindexObject()
        self.flush()
        document = self.document()
        # It gets the declared field, but no other private one.
        self.assertEqual("salary: True, notes: False", document["has_salary"])
        self.assertEqual("salary: False, notes: False", document["band"])
        self.assertNotIn("geheim93", json.dumps(document))

    def add_text_index(self, *sources):
        """An index that puts the text of several indexers together, which report what they see."""
        seen = {}

        def make_indexer(name, allowed):
            @indexer(IDexterityContent)
            @allow_private_fields(*allowed)
            def read(obj):
                notes = INotes(obj, None)
                seen[name] = (getattr(obj, "salary", None), notes and notes.notes)
                return f"{name}{bool(seen[name][0])}{bool(seen[name][1])}"

            return read

        for name, allowed in sources:
            self.add_indexer(make_indexer(name, allowed), name, add_index=False)
        settings = SimpleNamespace(
            doc_attr=",".join(name for name, _allowed in sources),
            index_type="Okapi BM25 Rank",
            lexicon_id="plone_lexicon",
        )
        self.catalog.addIndex("facts", "ZCTextIndex", settings)
        self.connector.clear()
        self.server.requests.clear()
        seen.clear()
        return seen

    def test_each_indexer_of_a_text_index_only_reads_what_it_has_declared(self):
        salary, notes, nothing = ("alpha", ["salary"]), ("beta", ["notes"]), ("gamma", [])
        expected = {
            "alpha": ("geheim93", None),
            "beta": (None, "vertraulich"),
            "gamma": (None, None),
        }
        texts = {"alpha": "alphaTrueFalse", "beta": "betaFalseTrue", "gamma": "gammaFalseFalse"}
        for sources in ((salary, nothing), (nothing, salary), (salary, notes), (notes, nothing, salary)):
            for idxs in ([], ["facts"]):
                names = [name for name, _allowed in sources]
                with self.subTest(names, idxs=idxs):
                    seen = self.add_text_index(*sources)
                    processor = getUtility(ITypesenseSearchIndexQueueProcessor, name="typesense")
                    data = processor.get_data(None, idxs, self.person)
                    self.catalog.delIndex("facts")
                    self.assertEqual({name: expected[name] for name in names}, seen)
                    self.assertEqual([texts[name] for name in names], data["facts"].split())

    def test_the_catalog_does_not_check_the_permission(self):
        """The documentation warns about this: anybody can guess a field with its own index."""
        logout()
        self.assertEqual(["jane"], [brain.getId for brain in self.catalog(salary="geheim93")])

    def test_the_index_of_the_field_cannot_move_to_typesense(self):
        with self.assertRaisesRegex(ValueError, "salary"):
            replace_indexes(["salary"])
        names = MappingAdapter(self.catalog).get_field_names()
        self.assertFalse({"salary", "exact_salary", "sort_salary"} & names)

    def test_ordinary_content_is_not_copied(self):
        page = api.content.create(self.portal, "Document", id="page", title="Page")
        self.assertIs(page, without_restricted_fields(page)[0])
