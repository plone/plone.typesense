"""Finding an item takes "Access contents information", and reading its content takes "View"."""

import json
from unittest import mock

import transaction
from AccessControl import getSecurityManager
from Acquisition import aq_base
from plone import api
from plone.app.testing import (
    TEST_USER_ID,
    TEST_USER_NAME,
    applyProfile,
    login,
    logout,
    setRoles,
)
from plone.app.textfield.value import RichTextValue
from plone.uuid.interfaces import IUUID

from plone.typesense import maintenance
from plone.typesense.queueprocessor import (
    get_not_viewable,
    remember_unsent,
    remember_viewable,
)
from plone.typesense.read_permissions import is_viewable
from plone.typesense.replacement import replace_indexes
from plone.typesense.services.private_fields import PrivateFields
from plone.typesense.tests.test_read_permissions import PersonBase
from plone.typesense.tests.test_transactions import TransactionTestCase

VIEW, ACCESS = "View", "Access contents information"
QUEUE = "plone.typesense.queueprocessor"


class TestIsViewable(TransactionTestCase):
    def check(self, expected, view, access, local_roles=()):
        self.page.manage_permission(VIEW, view)
        self.page.manage_permission(ACCESS, access)
        for name, role in local_roles:
            self.page.manage_setLocalRoles(name, [role])
        with self.subTest(view=view, access=access, local_roles=local_roles):
            self.assertIs(expected, is_viewable(self.page))
        self.page.manage_delLocalRoles([name for name, _role in local_roles])

    def test_everybody_who_finds_an_item_has_to_view_it(self):
        self.check(True, ["Anonymous"], ["Anonymous"])
        self.check(True, ["Anonymous"], ["Manager"])
        self.check(True, ["Manager", "Reader"], ["Manager", "Reader"])
        self.check(True, ["Authenticated"], ["Manager", "Member"])
        self.check(False, ["Authenticated"], ["Anonymous"])
        self.check(False, ["Manager"], ["Anonymous"])
        self.check(False, ["Manager"], ["Authenticated"])
        self.check(False, ["Manager"], ["Manager", "Reader"])
        self.check(False, [], ["Manager"])

    def test_local_roles(self):
        self.check(True, ["Manager", "Editor"], ["Manager", "Editor"], [("staff", "Editor")])
        self.check(False, ["Manager"], ["Manager", "Owner"], [("staff", "Owner")])
        self.check(True, ["Manager", "Owner"], ["Manager", "Owner"], [("staff", "Owner")])

    def test_the_workflows_of_plone(self):
        self.assertTrue(is_viewable(self.portal))
        for name in ("simple_publication_workflow", "intranet_workflow", "one_state_workflow"):
            workflow = self.portal.portal_workflow[name]
            for state in workflow.states.objectIds():
                roles = workflow.states[state].permission_roles
                for permission in (VIEW, ACCESS):
                    self.page.manage_permission(permission, list(roles[permission]))
                self.assertTrue(is_viewable(self.page), (name, state))


class TestContentThatOnlySomeMayView(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.page.text = RichTextValue("<p>zimtschnecke</p>", "text/html", "text/html")
        self.page.reindexObject()
        self.flush()
        self.assertEqual(["bagel"], self.ids(SearchableText="zimtschnecke"))

    def set_viewers(self, *roles):
        """Change only the permission, like a new workflow state or a shared folder does."""
        self.page.manage_permission(VIEW, list(roles))
        self.page.reindexObjectSecurity()
        self.flush()

    def assert_text(self, *found):
        self.assertEqual([*found], self.ids(SearchableText="zimtschnecke"))
        self.assertEqual(bool(found), "zimtschnecke" in json.dumps(self.document(self.page)))

    def test_the_text_of_a_public_document_is_removed(self):
        self.set_viewers("Manager")
        for user in ("manager", "anonymous"):
            with self.subTest(user):
                self.assert_text()
                self.assertEqual(["bagel"], self.ids(Title="bagel"))
                self.assertEqual(["bagel"], self.ids(SearchableText="bagel food"))
            logout()
        self.assertFalse(getSecurityManager().checkPermission(VIEW, self.page))

    def test_the_text_comes_back(self):
        self.set_viewers("Manager")
        self.page.reindexObject(idxs=["Title"])
        self.flush()
        self.assert_text()
        self.set_viewers("Anonymous")
        self.assert_text("bagel")
        logout()
        self.assert_text("bagel")

    def test_private_content_keeps_its_text(self):
        api.content.transition(self.page, "retract")
        self.flush()
        self.assert_text("bagel")
        logout()
        self.assertEqual([], self.ids(SearchableText="zimtschnecke"))

    def test_local_roles_and_groups(self):
        api.content.transition(self.page, "retract")
        api.group.create("readers")
        api.user.create(username="jane", email="jane@example.com")
        api.group.add_user(groupname="readers", username="jane")
        self.page.manage_setLocalRoles("readers", ["Reader"])
        self.page.reindexObjectSecurity()
        self.flush()
        with api.env.adopt_user("jane"):
            self.assert_text("bagel")
        # Readers still find the page, but only managers may view it.
        self.set_viewers("Manager")
        with api.env.adopt_user("jane"):
            self.assert_text()
            self.assertEqual(["bagel"], self.ids(Title="bagel"))
        api.group.remove_user(groupname="readers", username="jane")
        with api.env.adopt_user("jane"):
            self.assertEqual([], self.ids(Title="bagel"))

    def test_the_text_of_a_file(self):
        with mock.patch(f"{QUEUE}.get_searchable_blob_text", return_value="rosinenbrot"):
            self.page.reindexObject()
            self.flush()
            self.assertEqual(["bagel"], self.ids(SearchableText="rosinenbrot"))
            self.set_viewers("Manager")
        self.assertEqual([], self.ids(SearchableText="rosinenbrot"))
        self.assertNotIn("rosinenbrot", json.dumps(self.document(self.page)))

    def test_an_uninstall_forgets_these_items(self):
        self.set_viewers("Manager")
        remember_unsent(self.catalog, {"retracted": {"/plone/retracted"}})
        maintenance.reindex_site()
        names = {name for name in vars(aq_base(self.catalog)) if name.startswith("_typesense_")}
        self.assertEqual(3, len(names))
        applyProfile(self.portal, "plone.typesense:uninstall")
        self.assertFalse(names & {*vars(aq_base(self.catalog))})
        transaction.abort()

    def test_snippets_do_not_show_the_text(self):
        prefix = "plone.typesense.typesense_controlpanel"
        api.portal.set_registry_record(f"{prefix}.highlight", True)
        self.set_viewers("Manager")
        (brain,) = self.catalog(SearchableText="bagel")
        self.assertNotIn("zimtschnecke", brain.Description)

    def test_an_aborted_change(self):
        self.page.manage_permission(VIEW, ["Manager"])
        self.page.reindexObjectSecurity()
        self.assertEqual([], self.ids(SearchableText="zimtschnecke"))
        transaction.abort()
        self.assert_text("bagel")
        self.page.reindexObjectSecurity()
        self.flush()
        self.assert_text("bagel")

    def test_a_rebuild_and_a_synchronization(self):
        self.set_viewers("Manager")
        for repair in (maintenance.rebuild, maintenance.synchronize):
            self.document(self.page)["SearchableText"] = ["zimtschnecke"]
            self.document(self.page)["catalog_version"] = "old"
            repair()
            self.assert_text()
        self.assertEqual(0, maintenance.synchronize()["outdated"])
        self.set_viewers("Anonymous")
        self.assert_text("bagel")

    def test_another_process_changes_the_permission_during_a_rebuild(self):
        index, use_collection = self.connector.index, self.connector.use_collection
        published = []

        def index_and_change(*args):
            result = index(*args)
            if IUUID(self.page) not in get_not_viewable(self.other_catalog()[0]):
                catalog, transactions = self.other_catalog()
                page = catalog.unrestrictedTraverse("/".join(self.page.getPhysicalPath()))
                page.manage_permission(VIEW, ["Manager"])
                remember_viewable(catalog, IUUID(self.page), False)
                transactions.commit()
            return result

        def look_and_use(name):
            published.append(json.dumps(self.server.documents[name]))
            use_collection(name)

        with (
            mock.patch.object(self.connector, "index", index_and_change),
            mock.patch.object(self.connector, "use_collection", look_and_use),
        ):
            maintenance.rebuild()
        self.assertNotIn("zimtschnecke", published[0])
        self.assert_text()


class TestFieldsThatNeedView(PersonBase):
    """The motto of a person has the read permission ``zope2.View``."""

    def set_viewers(self, *roles):
        self.person.manage_permission(ACCESS, ["Anonymous"])
        self.person.manage_permission(VIEW, list(roles))
        self.person.reindexObjectSecurity()
        self.flush()

    def get_private_fields(self):
        request = self.layer["request"].clone()
        request.form["UID"] = IUUID(self.person)
        service = PrivateFields()
        service.context, service.request = self.portal, request
        return service.reply()["items"]

    def test_the_value_follows_the_permission(self):
        self.set_viewers("Anonymous")
        self.assertIn("carpe", json.dumps(self.document()))
        self.assertNotIn("motto", self.document()["private_fields"])

        self.server.requests.clear()
        self.set_viewers("Manager")
        self.assertNotIn("carpe", json.dumps([self.document(), self.server.requests], default=str))
        self.assertIn("motto", self.document()["private_fields"])
        self.assertEqual("Jane", self.document()["Title"])

    def test_who_may_view_the_item_still_reads_the_field(self):
        replace_indexes(["SearchableText"])
        self.set_viewers("Manager")
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        login(self.portal, TEST_USER_NAME)
        (item,) = self.get_private_fields()
        self.assertEqual("carpe", item["motto"])
        logout()
        self.assertEqual(["jane"], [brain.getId for brain in self.catalog(SearchableText="jane")])
        self.assertEqual([], [brain.getId for brain in self.catalog(SearchableText="carpe")])
        self.assertEqual([], [item for item in self.get_private_fields() if "motto" in item])
