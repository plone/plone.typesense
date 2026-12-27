"""Every query has to return what the stock portal_catalog returns.

The same queries run before and after Typesense takes over the indexes, for an
anonymous visitor and for a manager.  They need a real server: a fake cannot tell
how Typesense tokenises, folds and limits.
"""

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from plone import api
from plone.app.testing import login
from plone.app.testing import logout
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.app.testing import TEST_USER_NAME
from plone.typesense import maintenance
from plone.typesense.replacement import is_replaceable
from plone.typesense.replacement import replace_indexes
from plone.typesense.replacement import restore_indexes
from plone.typesense.tests.catalog_queries import build_queries
from plone.typesense.tests.test_real_typesense_contract import _richtext
from plone.typesense.tests.test_real_typesense_contract import RealTypesenseBase

import transaction


TEXTS = ("Title", "Description", "SearchableText")
TOPICS = (
    "Forschung",
    "Lehre und Studium",
    "Zulassung zum Master",
    "Bibliothek",
    "Prüfungsordnung",
    "C++ für Einsteiger",
    "Klima-Wandel & Umwelt",
    "Öffnungszeiten der Mensa",
)
NOW = datetime.now(timezone.utc)


class TestSameResultsAsTheCatalog(RealTypesenseBase):
    def setUp(self):
        super().setUp()
        api.portal.set_registry_record("plone.typesense.typesense_controlpanel.enabled", False)
        workflow = api.portal.get_tool("portal_workflow")
        workflow.setDefaultChain("simple_publication_workflow")
        for name in ("studium", "studium-generale", "forschung"):
            section = api.content.create(self.portal, "Folder", name, title=name.title())
            api.content.transition(section, "publish")
            self.fill(section)
            self.fill(api.content.create(section, "Folder", "archiv", title="Archiv"))
        transaction.commit()

    def tearDown(self):
        # The layer keeps what a test commits.
        login(self.portal, TEST_USER_NAME)
        restore_indexes()
        for name in ("studium", "studium-generale", "forschung"):
            api.content.delete(self.portal[name])
        transaction.commit()
        super().tearDown()

    def fill(self, container):
        for number, topic in enumerate(TOPICS):
            kind = ("Document", "News Item", "Event")[number % 3]
            begin = NOW + timedelta(days=30 * (number - 4))
            dates = {"start": begin, "end": begin + timedelta(hours=2)} if kind == "Event" else {}
            item = api.content.create(
                container,
                kind,
                f"seite-{number}",
                title=f"{topic} {container.title}",
                description=f"Informationen über {topic}, Raum A-{number}.",
                subject=(topic, "Universität", "universitaet")[: number % 4],
                text=_richtext(f"<p>{topic} am Campus Süd, {TOPICS[number - 3]}</p>"),
                **dates,
            )
            if number % 4:
                api.content.transition(item, "publish")
                item.setEffectiveDate(begin.strftime("%Y-%m-%d"))
            if number % 5 == 4:
                item.setExpirationDate((NOW - timedelta(days=1)).strftime("%Y-%m-%d"))
            item.exclude_from_nav = number % 2 == 0
            item.reindexObject()

    def answers(self, queries):
        answers = {}
        for user in (None, TEST_USER_NAME):
            logout() if user is None else login(self.portal, user)
            for name, query in queries.items():
                result = self.catalog(**query)
                answers[user, name] = (
                    result.actual_result_count,
                    [(brain.getPath(), self.sort_values(brain, query)) for brain in result],
                )
        return answers

    def sort_values(self, brain, query):
        """What a query sorts by; items with equal values may come in any order."""
        names = query.get("sort_on", ())
        names = (names,) if isinstance(names, str) else names
        values = self.stock_values[brain.getPath()]
        return [values[name] for name in names if name in values]

    def assert_same_answers(self, names):
        self.stock_values = {
            path: {
                name: self.catalog._catalog.getIndex(name).getEntryForObject(record)
                for name in ("sortable_title", "effective", "portal_type")
            }
            for path, record in self.catalog._catalog.uids.items()
        }
        brains = [self.catalog._catalog[record] for record in self.catalog._catalog.data]
        brains.sort(key=lambda brain: brain.getPath())
        queries = build_queries(brains, "/".join(self.portal.getPhysicalPath()))
        expected = self.answers(queries)
        self.assertGreater(sum(1 for count, _brains in expected.values() if count), 100)

        values = {
            name: dict(self.catalog._catalog.getIndex(name).uniqueValues(withLengths=1))
            for name in ("Subject", "portal_type", "review_state", "Type", "getId")
        }

        api.portal.set_registry_record("plone.typesense.typesense_controlpanel.enabled", True)
        maintenance.reindex_site(clear=True)
        replace_indexes(names)
        transaction.commit()

        for name, counts in values.items():
            with self.subTest(values=name):
                index = self.catalog._catalog.getIndex(name)
                self.assertEqual(counts, dict(index.uniqueValues(withLengths=1)))
        for (user, name), (count, found) in self.answers(queries).items():
            with self.subTest(query=name, user=user or "anonymous", catalog=queries[name]):
                expected_count, expected_brains = expected[user, name]
                self.assertEqual(expected_count, count)
                if "sort_on" in queries[name]:
                    order = [values for _path, values in found]
                    self.assertEqual([values for _path, values in expected_brains], order)
                if not {"b_size", "sort_limit"} & set(queries[name]):
                    self.assertEqual(sorted(expected_brains), sorted(found))

    def test_text_indexes(self):
        self.assert_same_answers(TEXTS)

    def test_all_indexes(self):
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        names = [name for name in self.catalog.indexes() if is_replaceable(self.catalog, name)]
        self.assertGreater(len(names), 25)
        self.assert_same_answers(names)
