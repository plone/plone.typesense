"""Plone keeps working when Typesense holds the data of catalog indexes."""

import json
from importlib.resources import files
from unittest import mock
from xml.dom import minidom

import transaction
from AccessControl.Permission import Permission
from DateTime import DateTime
from Products.GenericSetup.interfaces import IBody
from Products.GenericSetup.testing import DummySetupEnviron
from Products.ZCTextIndex.interfaces import IZCTextIndex
from zope.component import getMultiAdapter, getUtility
from zope.interface import alsoProvides
from zope.schema.interfaces import IVocabularyFactory
from ZPublisher.HTTPRequest import record

from plone import api
from plone.app.contentlisting.interfaces import IContentListing
from plone.app.testing import TEST_USER_ID, TEST_USER_NAME, login, logout, setRoles
from plone.app.uuid.utils import uuidToPhysicalPath
from plone.registry.interfaces import IRegistry
from plone.restapi.controlpanels import IControlpanel
from plone.restapi.interfaces import IDeserializeFromJson
from plone.restapi.search.handler import SearchHandler
from plone.typesense import maintenance
from plone.typesense.catalogindex import TypesenseIndex, replaced_indexes
from plone.typesense.interfaces import IPloneTypesenseLayer
from plone.typesense.queueprocessor import get_unsent
from plone.typesense.replacement import (
    add_deleted_text_indexes,
    is_replaceable,
    replace_indexes,
    restore_indexes,
)
from plone.typesense.tests.test_end_to_end_indexing import TypesenseEndToEndBase
from plone.typesense.utils import get_ts_only_indexes
from typesense.exceptions import ObjectNotFound

TEXTS = ("Title", "Description", "SearchableText")
CONNECTOR = "plone.typesense.global_utilities.typesense"
PREFIX = "plone.typesense.typesense_controlpanel"


def import_catalog_xml(catalog):
    """Import Plone's own indexes again, as the profile of an add-on does with its indexes."""
    profile = files("Products.CMFPlone") / "profiles" / "default" / "catalog.xml"
    root = minidom.parseString(profile.read_bytes()).documentElement
    for index in root.getElementsByTagName("index"):
        # GenericSetup cannot import the existing event dates, not even in a stock Plone.
        if index.getAttribute("name") in ("start", "end"):
            root.removeChild(index)
    environment = DummySetupEnviron()
    environment._should_purge = False
    getMultiAdapter((catalog, environment), IBody).body = root.toxml("utf-8")


class ReplacementTestCase(TypesenseEndToEndBase):
    replaced = TEXTS

    def setUp(self):
        super().setUp()
        self.catalog = api.portal.get_tool("portal_catalog")
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setChainForPortalTypes(("Document",), ("simple_publication_workflow",))
        self.page = self.create("bagel", "Bagel with cheese", subject=("food", "Zürich"))
        self.toast = self.create("toast", "Toast with cheese", subject=("food",))
        api.content.transition(self.page, "publish")
        self.flush()
        maintenance.reindex_site()
        replace_indexes(self.replaced, is_experiment=True)
        self.flush()

    def create(self, id_, title, **values):
        return api.content.create(self.portal, "Document", id_, title=title, **values)

    def ids(self, **query):
        return sorted(brain.getId for brain in self.catalog(**query))


class TestReplacedTextIndexes(ReplacementTestCase):
    def test_portal_catalog_has_no_data_but_still_lists_the_indexes(self):
        self.assertEqual(set(TEXTS), replaced_indexes(self.catalog))
        for name in TEXTS:
            self.assertIn(name, self.catalog.indexes())
            index = self.catalog._catalog.getIndex(name)
            self.assertEqual("ZCTextIndex", index.meta_type)
            self.assertTrue(IZCTextIndex.providedBy(index))
            self.assertEqual(0, index.replaced.index.length())
        self.assertEqual(0, len(self.catalog.plone_lexicon.words()))

    def test_the_index_survives_in_the_database(self):
        connection = self.portal._p_jar
        transaction.savepoint()
        connection.cacheMinimize()
        self.assertIsInstance(self.catalog._catalog.indexes["Title"], TypesenseIndex)
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_plone_api(self):
        self.assertEqual(
            ["bagel"], [brain.getId for brain in api.content.find(SearchableText="bagel")]
        )

    def test_the_search_page(self):
        self.layer["request"].form["SearchableText"] = "bag"
        view = getMultiAdapter((self.portal, self.layer["request"]), name="search")
        self.assertEqual(["bagel"], [item.getId() for item in view.results(batch=False)])

    def test_the_live_search(self):
        self.layer["request"].form["q"] = "toa"
        view = getMultiAdapter((self.portal, self.layer["request"]), name="search")
        self.assertIn("SearchableText", view.filter_query({"SearchableText": "toa"}))

    def test_a_collection(self):
        builder = getMultiAdapter((self.portal, self.layer["request"]), name="querybuilderresults")
        criterion = {
            "i": "SearchableText",
            "o": "plone.app.querystring.operation.string.contains",
            "v": "cheese",
        }
        results = builder(query=[criterion], sort_on="sortable_title")
        self.assertTrue(IContentListing.providedBy(results))
        self.assertEqual(["bagel", "toast"], [item.getId() for item in results])

    def test_the_rest_api(self):
        result = SearchHandler(self.portal, self.layer["request"]).search(
            {"SearchableText": "bagel", "metadata_fields": ["getId"]}
        )
        self.assertEqual(1, result["items_total"])

    def test_queries_zcatalog_evaluates_itself(self):
        query = {"SearchableText": "cheese", "sort_on": "getObjPositionInParent"}
        self.assertEqual(["bagel", "toast"], [brain.getId for brain in self.catalog(**query)])
        for text, expected in (
            ('"toast with" OR bagel', ["bagel", "toast"]),
            ('(cheese OR "toast with") AND NOT bagel', ["toast"]),
            ("chee*", ["bagel", "toast"]),
        ):
            self.assertEqual(expected, sorted(self.ids(**{**query, "SearchableText": text})), text)

    def test_private_content_stays_private(self):
        logout()
        self.assertEqual(["bagel"], self.ids(SearchableText="cheese"))
        by_position = {"SearchableText": "cheese", "sort_on": "getObjPositionInParent"}
        self.assertEqual(["bagel"], self.ids(**by_position))
        self.layer["request"].form["SearchableText"] = "cheese"
        view = getMultiAdapter((self.portal, self.layer["request"]), name="typesense-search")
        self.assertEqual(["bagel"], [brain.getId for brain in view.results()])

    def test_an_edit_is_found(self):
        self.page.title = "Croissant"
        self.page.reindexObject()
        self.assertEqual([], self.ids(Title="bagel"))
        self.assertEqual(["bagel"], self.ids(Title="croissant"))

    def test_a_removed_value_is_not_found_any_more(self):
        self.page.description = "butter"
        self.page.reindexObject(idxs=["Description"])
        self.assertEqual(["bagel"], self.ids(Description="butter"))
        self.page.description = ""
        self.page.reindexObject()
        self.assertEqual([], self.ids(Description="butter"))

    def test_a_change_of_a_document_typesense_has_lost(self):
        self.connector.delete([api.content.get_uuid(self.page)])
        self.page.reindexObject(idxs=["Subject"])
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_an_aborted_transaction_leaves_no_traces(self):
        before = {doc["id"]: doc for doc in self.server.all_documents()}
        self.page.title = "Croissant"
        self.page.reindexObject()
        api.content.rename(self.toast, "crisp")
        self.create("pretzel", "Pretzel")
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        self.assertEqual(["bagel"], self.ids(Title="croissant"))
        transaction.abort()
        self.assertEqual(before, {doc["id"]: doc for doc in self.server.all_documents()})

    def test_deleted_content(self):
        api.content.delete(self.page)
        self.assertEqual([], self.ids(Title="bagel"))

    def test_nothing_matches_when_typesense_is_down(self):
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        with self.assertLogs("plone.typesense", "ERROR"):
            self.assertEqual([], self.ids(SearchableText="cheese", portal_type="Document"))
        self.assertEqual(["bagel", "toast"], self.ids(portal_type="Document"))

    def test_content_can_be_saved_when_typesense_is_down(self):
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        with self.assertLogs("plone.typesense", "ERROR"):
            self.create("pretzel", "Pretzel")
            self.flush()
        self.assertEqual(["pretzel"], self.ids(id="pretzel"))

    def test_changes_from_an_outage_are_sent_with_a_later_change(self):
        port = api.portal.get_registry_record(f"{PREFIX}.port")
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        with self.assertLogs("plone.typesense", "ERROR"):
            self.create("pretzel", "Pretzel")
            api.content.transition(self.page, "retract")
            api.content.delete(self.toast)
            self.flush()
        api.portal.set_registry_record(f"{PREFIX}.port", port)
        self.flush()
        self.assertGreaterEqual(len(get_unsent(self.catalog)), 3)
        # Nobody finds outdated documents until then.
        sorted_by_catalog = {"sort_on": "getObjPositionInParent"}
        for options in ({}, sorted_by_catalog):
            self.assertEqual([], self.ids(Title="bagel", **options))
        self.create("roll", "Roll")
        self.flush()
        self.assertEqual({}, get_unsent(self.catalog))
        self.assertEqual(["pretzel"], self.ids(Title="pretzel"))
        self.assertEqual([], self.ids(Title="toast"))
        logout()
        self.assertEqual([], self.ids(Title="bagel"))

    def test_an_outage_does_not_delay_every_search(self):
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 1)
        with (
            self.assertLogs("plone.typesense", "ERROR"),
            mock.patch("time.sleep"),
            mock.patch("socket.create_connection", side_effect=ConnectionRefusedError) as connect,
        ):
            self.assertEqual([], self.ids(SearchableText="cheese"))
            attempts = connect.call_count
            self.assertGreater(attempts, 0)
            for _search in range(2):
                self.assertEqual([], self.ids(SearchableText="cheese"))
            self.assertEqual(attempts, connect.call_count)
            with mock.patch(f"{CONNECTOR}.PAUSE_AFTER_FAILURE", 0):
                self.connector._unavailable = None
                self.ids(SearchableText="cheese")
                self.ids(SearchableText="cheese")
            self.assertGreaterEqual(connect.call_count, 3 * attempts)

    def test_a_rejected_request_does_not_count_as_an_outage(self):
        with self.assertRaises(ObjectNotFound), self.connector.request() as client:
            client.collections["missing"].retrieve()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_the_catalog_profile_of_an_addon_keeps_the_replacement(self):
        import_catalog_xml(self.catalog)
        self.assertEqual(set(TEXTS), replaced_indexes(self.catalog))

    def test_clearing_the_catalog(self):
        self.catalog.clearFindAndRebuild()
        self.flush()
        self.assertEqual(["bagel"], self.ids(Title="bagel"))

    def test_restoring(self):
        self.assertEqual(sorted(TEXTS), restore_indexes())
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertEqual(set(), get_ts_only_indexes() & set(TEXTS))
        self.assertEqual(["bagel"], self.ids(Title="bagel"))
        self.assertEqual(["bagel", "toast"], self.ids(SearchableText="cheese"))

    def test_uninstalling_restores_them(self):
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        setup = api.portal.get_tool("portal_setup")
        setup.runAllImportStepsFromProfile("profile-plone.typesense:uninstall")
        self.assertEqual(["bagel"], self.ids(Title="bagel"))
        transaction.abort()


class TestReplacedOtherIndexes(ReplacementTestCase):
    replaced = (
        "Subject",
        "UID",
        "allowedRolesAndUsers",
        "effectiveRange",
        "is_folderish",
        "modified",
        "path",
        "portal_type",
        "sortable_title",
    )

    def test_tags(self):
        index = self.catalog._catalog.getIndex("Subject")
        self.assertEqual("KeywordIndex", index.meta_type)
        self.assertEqual(["Zürich", "food"], index.uniqueValues())
        self.assertEqual([("Zürich", 1), ("food", 2)], index.uniqueValues(withLengths=1))
        vocabulary = getUtility(IVocabularyFactory, "plone.app.vocabularies.Keywords")(self.portal)
        self.assertEqual({"Zürich", "food"}, {term.value for term in vocabulary})
        self.assertEqual(["bagel"], self.ids(Subject="Zürich"))
        self.assertEqual([], self.ids(Subject="zurich"))

    def test_an_object_by_its_uid(self):
        self.assertEqual(self.page, api.content.get(UID=api.content.get_uuid(self.page)))

    def test_a_link_is_resolved_with_one_request(self):
        uid = api.content.get_uuid(self.page)
        before = len(self.server.requests)
        self.assertEqual("/".join(self.page.getPhysicalPath()), uuidToPhysicalPath(uid))
        self.assertEqual(1, len(self.server.requests) - before)

    def test_new_content_can_be_found_by_its_uid_right_away(self):
        page = self.create("pretzel", "Pretzel")
        self.assertEqual(page, api.content.get(UID=api.content.get_uuid(page)))

    def test_a_folder_listing(self):
        path = "/".join(self.portal.getPhysicalPath())
        query = {"path": {"query": path, "depth": 1}, "portal_type": "Document"}
        for sort_on in ("getObjPositionInParent", "sortable_title"):
            brains = self.catalog(**query, sort_on=sort_on, sort_order="descending")
            self.assertEqual(["toast", "bagel"], [brain.getId for brain in brains])

    def test_private_content_stays_private(self):
        logout()
        self.assertEqual(["bagel"], self.ids(portal_type="Document"))
        by_position = {"portal_type": "Document", "sort_on": "getObjPositionInParent"}
        self.assertEqual(["bagel"], self.ids(**by_position))

    def test_a_user_name_that_looks_alike_gives_no_access(self):
        api.user.create(username="j.doe", email="a@example.com", password="secret-1234")
        api.user.create(username="jdoe", email="b@example.com", password="secret-1234")
        api.user.grant_roles(username="j.doe", obj=self.toast, roles=["Reader"])
        self.toast.reindexObjectSecurity()
        self.flush()
        for name, expected in (("j.doe", ["bagel", "toast"]), ("jdoe", ["bagel"])):
            login(self.portal, name)
            self.assertEqual(expected, self.ids(portal_type="Document"), name)
        login(self.portal, TEST_USER_NAME)
        setRoles(self.portal, TEST_USER_ID, ["Manager"])

    def test_a_query_typesense_has_no_expression_for(self):
        self.assertEqual(["bagel"], self.ids(path={"query": "bagel", "level": 1}))

    def test_the_catalog_profile_of_an_addon_keeps_the_replacement(self):
        import_catalog_xml(self.catalog)
        self.assertEqual(set(self.replaced), replaced_indexes(self.catalog))
        self.assertEqual(["bagel"], self.ids(Subject="Zürich"))

    def test_one_request_answers_all_criteria_zcatalog_sorts_by_position(self):
        path = "/".join(self.portal.getPhysicalPath())
        before = len(self.server.requests)
        brains = self.catalog(
            path={"query": path, "depth": 1},
            portal_type="Document",
            is_folderish=False,
            sort_on="getObjPositionInParent",
        )
        self.assertEqual(["bagel", "toast"], [brain.getId for brain in brains])
        self.assertEqual(1, len(self.server.requests) - before)

    def test_moving_a_folder(self):
        self.portal.portal_types["Folder"].global_allow = True
        folder = api.content.create(self.portal, "Folder", "breakfast")
        api.content.move(self.page, folder)
        path = "/".join(folder.getPhysicalPath())
        self.assertEqual(["bagel"], self.ids(path=path, portal_type="Document"))
        api.content.rename(folder, "brunch")
        self.assertEqual([], self.ids(path=path, portal_type="Document"))
        path = "/".join(folder.getPhysicalPath())
        self.assertEqual(["bagel"], self.ids(path=path, portal_type="Document"))

    def test_the_results_stay_visible_unsorted_when_typesense_is_down(self):
        restore_indexes(set(self.replaced) - {"sortable_title"})
        api.portal.set_registry_record(f"{PREFIX}.port", "1")
        api.portal.set_registry_record(f"{PREFIX}.num_retries", 0)
        with self.assertLogs("plone.typesense", "ERROR"):
            found = self.ids(portal_type="Document", sort_on="sortable_title")
        self.assertEqual(["bagel", "toast"], found)


class TestReplacing(TypesenseEndToEndBase):
    def setUp(self):
        super().setUp()
        self.catalog = api.portal.get_tool("portal_catalog")
        api.content.create(self.portal, "Document", "bagel", title="Bagel")
        self.flush()

    def test_typesense_needs_all_documents_first(self):
        maintenance.reindex_site()
        self.connector.delete([api.content.get_uuid(self.portal.bagel)])
        with self.assertRaisesRegex(ValueError, "lacks 1 documents"):
            replace_indexes(TEXTS)
        self.assertEqual(set(), replaced_indexes(self.catalog))

    def test_the_position_in_a_folder_cannot_be_replaced(self):
        self.assertFalse(is_replaceable(self.catalog, "getObjPositionInParent"))
        with self.assertRaisesRegex(ValueError, "getObjPositionInParent"):
            replace_indexes(["Title", "getObjPositionInParent"])
        self.assertEqual(set(), replaced_indexes(self.catalog))

    def test_the_indexes_that_protect_content_stay_in_the_catalog(self):
        maintenance.reindex_site()
        for name in ("UID", "path", "allowedRolesAndUsers", "effectiveRange"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, name):
                replace_indexes(["Title", name])
        self.assertEqual(set(), replaced_indexes(self.catalog))
        replace_indexes(["path"], is_experiment=True)
        self.assertEqual({"path"}, replaced_indexes(self.catalog))

    def test_replacing_routes_the_queries(self):
        maintenance.reindex_site()
        replace_indexes(["Subject"])
        self.assertIn("Subject", get_ts_only_indexes())
        self.assertEqual([], replace_indexes(["Subject"]))

    def test_a_deleted_text_index_comes_back(self):
        self.catalog.delIndex("SearchableText")
        self.assertEqual(["SearchableText"], add_deleted_text_indexes())
        self.catalog.reindexIndex("SearchableText", None)
        registry = getUtility(IRegistry)
        registry[f"{PREFIX}.enabled"] = False
        self.assertEqual(1, len(self.catalog(SearchableText="bagel")))


class TestLikeTheCatalog(ReplacementTestCase):
    """Details of ``CatalogTool.searchResults`` and ZCatalog that are easy to miss."""

    def test_only_a_path_argument_can_show_expired_content(self):
        Permission("Access inactive portal content", (), self.page).setRoles(["Anonymous"])
        self.page.setExpirationDate(DateTime() - 1)
        self.page.reindexObject()
        self.flush()
        logout()
        path = "/".join(self.page.getPhysicalPath())
        self.assertEqual(["bagel"], self.ids(Title="bagel", path=path))
        self.assertEqual(0, len(self.catalog({"Title": "bagel", "path": path})))

    def test_other_spellings_of_the_sort_options(self):
        query = {"Title": "cheese", "sort-on": "sortable_title", "sort-order": "descending"}
        self.assertEqual(["toast", "bagel"], [brain.getId for brain in self.catalog(query)])

    def test_an_empty_batch(self):
        result = self.catalog(Title="cheese", sort_on="sortable_title", b_size=0)
        self.assertEqual(0, len(result))

    def test_a_query_plan_does_not_depend_on_the_answer(self):
        first, second = (
            self.catalog._catalog.getIndex("Title").make_query({"Title": "bagel"}) for _ in "12"
        )
        self.assertEqual(repr(first), repr(second))


class TestSortingByReplacedIndexes(ReplacementTestCase):
    replaced = ("Subject", "UID", "is_folderish", "Type")

    def test_the_order_is_the_same(self):
        def order():
            query = {"portal_type": "Document"}
            return {
                name: [brain.getId for brain in self.catalog(sort_on=name, **query)]
                for name in ("UID", "is_folderish", "Type")
            }

        # The order of several tags in the catalog index is random.
        self.assertEqual(2, len(self.catalog(portal_type="Document", sort_on="Subject")))
        replaced = order()
        restore_indexes()
        self.assertEqual(order(), replaced)

    def test_a_range_from_a_request_form(self):
        value = record()
        value.query, value.range = "Pa", "min"
        self.assertEqual(["bagel", "toast"], self.ids(Type=value, portal_type="Document"))
        value.query = "Pb"
        self.assertEqual([], self.ids(Type=value, portal_type="Document"))


class TestSwitchingOff(ReplacementTestCase):
    def test_the_registry_alone_does_not_switch_off_what_portal_catalog_needs(self):
        api.portal.set_registry_record(f"{PREFIX}.enabled", False)
        api.content.transition(self.page, "retract")
        self.flush()
        self.assertEqual(["bagel", "toast"], self.ids(SearchableText="cheese"))
        logout()
        self.assertEqual([], self.ids(SearchableText="cheese"))

    def test_the_rest_api_restores_the_indexes(self):
        request = self.layer["request"]
        request["BODY"] = json.dumps({"enabled": False})
        panel = getMultiAdapter((self.portal, request), IControlpanel, "typesense_controlpanel")
        alsoProvides(request, IPloneTypesenseLayer)
        IDeserializeFromJson(panel)()
        self.assertEqual(set(), replaced_indexes(self.catalog))
        self.assertFalse(self.connector.enabled)
        self.assertEqual(["bagel"], self.ids(Title="bagel"))
