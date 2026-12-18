import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

LOCALES_DIR = Path(__file__).resolve().parents[1] / "app" / "locales"
PLACEHOLDER = re.compile(r"\{[^}]*\}")
REQUIRED_KEYS = {"choose_language", "settings", "add_streamers", "stream_alert", "past_broadcast_card"}


class LocaleFilesTests(unittest.TestCase):
    def load_all(self):
        documents = {}
        for path in sorted(LOCALES_DIR.glob("*.json")):
            documents[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        return documents

    def test_locale_files_exist_and_match_their_file_names(self):
        documents = self.load_all()
        self.assertIn("en", documents)
        for stem, document in documents.items():
            with self.subTest(locale=stem):
                self.assertEqual(document["locale"], stem)
                self.assertTrue(document["name"].strip())
                self.assertTrue(document["flag"].strip())
                self.assertIsInstance(document["messages"], dict)

    def test_every_locale_has_the_same_keys_as_english(self):
        documents = self.load_all()
        english = documents["en"]["messages"]
        self.assertTrue(REQUIRED_KEYS <= set(english))
        for stem, document in documents.items():
            with self.subTest(locale=stem):
                self.assertEqual(set(document["messages"]), set(english))
                self.assertTrue(all(isinstance(value, str) and value.strip()
                                    for value in document["messages"].values()))

    def test_placeholders_match_english_for_every_message(self):
        documents = self.load_all()
        english = documents["en"]["messages"]
        for stem, document in documents.items():
            for key, value in document["messages"].items():
                with self.subTest(locale=stem, key=key):
                    self.assertEqual(
                        sorted(PLACEHOLDER.findall(value)),
                        sorted(PLACEHOLDER.findall(english[key])),
                    )


if __name__ == "__main__":
    unittest.main()
