"""What users read if something goes wrong, in English and in German."""

import json
import unittest
from importlib.resources import files
from unittest import mock

from pythongettext.msgfmt import Msgfmt
from zope.i18n import interpolate

from plone.typesense import _
from plone.typesense.errors import get_error_text
from plone.typesense.exposed_fields import ExposedPrivateFields
from plone.typesense.global_utilities.typesense import TypesenseError
from plone.typesense.maintenance import RejectedDocuments
from plone.typesense.replacement import IrreplaceableIndexes, MissingDocuments

LOCALES = files("plone.typesense") / "locales"


def read_catalog(path):
    """Return the texts of a ``.po`` file by their message id, without the untranslated ones."""
    parser = Msgfmt(path.read_bytes().splitlines(keepends=True), name=str(path))
    parser.read()
    return dict(parser.messages)


class TestGermanTexts(unittest.TestCase):
    def setUp(self):
        self.german = read_catalog(LOCALES / "de" / "LC_MESSAGES" / "plone.typesense.po")
        patcher = mock.patch("plone.typesense.errors.translate", self.translate)
        patcher.start()
        self.addCleanup(patcher.stop)

    def translate(self, message, context=None):
        return interpolate(self.german[message], message.mapping)

    def test_every_error_has_one(self):
        problem = _(
            "'${name}' of the content type '${type}' (${permission})",
            mapping={"name": "salary", "type": "person", "permission": "cmf.ReviewPortalContent"},
        )
        advice = [
            _("remove the index '${name}'", mapping={"name": "salary"}),
            _("do not mark it as searchable"),
        ]
        errors = {
            RejectedDocuments(3): ("did not store 3 documents", "hat 3 Dokumente nicht"),
            MissingDocuments(4): ("lacks 4 documents", "fehlen 4 Dokumente"),
            IrreplaceableIndexes(["UID", "path"]): (
                "replace these indexes: UID, path",
                "Indexe nicht ersetzen: UID, path",
            ),
            ExposedPrivateFields([(problem, advice)]): (
                "\n- 'salary' of the content type 'person' (cmf.ReviewPortalContent): "
                "remove the index 'salary', do not mark it as searchable\n",
                "\n- „salary“ des Inhaltstyps „person“ (cmf.ReviewPortalContent): "
                "den Index „salary“ entfernen, nicht als durchsuchbar kennzeichnen\n",
            ),
        }
        for error, (english, german) in errors.items():
            with self.subTest(type(error)):
                self.assertIn(english, str(error))
                self.assertIn(german, get_error_text(error, None))
                self.assertNotIn("${", str(error) + get_error_text(error, None))

    def test_the_errors_keep_their_types(self):
        self.assertIsInstance(RejectedDocuments(3), TypesenseError)
        for error in (MissingDocuments(4), IrreplaceableIndexes(["UID"])):
            self.assertIsInstance(error, ValueError)

    def test_backend_diagnostics_are_not_shown_to_users(self):
        self.assertNotIn('secret', get_error_text(RuntimeError('secret'), None))

    def test_no_text_is_missing(self):
        template = (LOCALES / "plone.typesense.pot").read_text().splitlines()
        ids = {json.loads(line[6:]) for line in template if line.startswith("msgid ")}
        self.assertGreater(len(ids), 80)
        self.assertEqual(set(), ids - self.german.keys())
