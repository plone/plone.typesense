"""GET @private-fields: a browser asks Plone for what Typesense does not have."""

from plone import api
from plone.app.testing import TEST_USER_NAME, TEST_USER_PASSWORD
from plone.testing.zope import Browser
from plone.uuid.interfaces import IUUID
from urllib.parse import urlencode

import json
import transaction

from plone.typesense.tests.test_read_permissions import PersonBase

NAMES = ["audit", "grade", "notes", "remarks", "salary"]


class TestPrivateFields(PersonBase):
    def setUp(self):
        super().setUp()
        self.portal.manage_permission("plone.restapi: Use REST API", ["Anonymous"])
        password = {"password": TEST_USER_PASSWORD}
        for name in ("reviewer", "visitor"):
            api.user.create(username=name, email=f"{name}@example.com", **password)
        # The permission only counts for this item.
        self.person.manage_setLocalRoles("reviewer", ["Reviewer"])
        self.page = api.content.create(self.portal, "Document", id="page", title="Page")
        self.hidden = api.content.create(self.portal, "person", id="hidden", salary="nobody")
        self.hidden.manage_permission("View", ["Manager"], acquire=False)
        self.hidden.manage_permission("Access contents information", ["Manager"], acquire=False)
        for item in (self.person, self.hidden):
            item.reindexObjectSecurity()
        self.flush()

    def get(self, user, *items):
        transaction.commit()
        browser = Browser(self.layer["app"])
        browser.raiseHttpErrors = False
        browser.addHeader("Accept", "application/json")
        if user:
            browser.addHeader("Authorization", f"Basic {user}:{TEST_USER_PASSWORD}")
        query = urlencode([("UID:list", IUUID(item, item)) for item in items])
        browser.open(f"{self.portal.absolute_url()}/@private-fields?{query}")
        self.headers = browser.headers
        return json.loads(browser.contents)

    def test_the_values_are_for_those_with_the_permission(self):
        (item,) = self.get("reviewer", self.person)["items"]
        self.assertEqual(NAMES, item["private_fields"])
        self.assertEqual(self.person.absolute_url(), item["@id"])
        values = {name: item[name] for name in NAMES}
        self.assertEqual(
            {
                "audit": None,
                "grade": "ordinary",
                "notes": "vertraulich",
                "remarks": None,
                "salary": "geheim93",
            },
            values,
        )
        self.assertNotIn("motto", item)

    def test_all_others_only_get_the_names(self):
        for user in (None, "visitor"):
            with self.subTest(user):
                answer = self.get(user, self.person)
                (item,) = answer["items"]
                self.assertEqual({"@id", "UID", "private_fields"}, {*item})
                self.assertEqual(NAMES, item["private_fields"])
                for value in ("geheim93", "vertraulich", "ordinary"):
                    self.assertNotIn(value, json.dumps(answer))

    def test_the_permission_counts_for_each_item(self):
        other = api.content.create(self.portal, "person", id="other", salary="other93")
        items = self.get("reviewer", self.person, other)["items"]
        self.assertEqual(["geheim93", None], [item.get("salary") for item in items])
        self.assertNotIn("salary", items[1])

    def test_the_items_keep_their_order(self):
        for items in ((self.page, self.person), (self.person, self.page, self.person)):
            found = [item["UID"] for item in self.get("reviewer", *items)["items"]]
            self.assertEqual(list(dict.fromkeys(map(IUUID, items))), found)

    def test_an_item_without_private_fields(self):
        (item,) = self.get("reviewer", self.page)["items"]
        self.assertEqual([], item["private_fields"])

    def test_items_the_user_may_not_see_look_like_missing_ones(self):
        for user in (None, "visitor", "reviewer"):
            self.assertEqual([], self.get(user, self.hidden, "missing")["items"])
        self.assertEqual(1, len(self.get(TEST_USER_NAME, self.hidden)["items"]))

    def test_the_answer_must_not_be_cached(self):
        self.get(None, self.person)
        self.assertEqual("private, no-store", self.headers["Cache-Control"])

    def test_the_uid_is_required(self):
        self.assertIn("UID", self.get(None)["message"])
