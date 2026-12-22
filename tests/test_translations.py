"""Translation files: same keys as English, non-empty, placeholders match.

Also checks every entity translation_key used in code exists in
strings.json, and strings.json matches translations/en.json.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "xprotect"
LANGS = ["es", "fr", "de", "it", "pt", "nl", "pl", "ja", "zh-Hans"]


def flatten(obj, prefix=""):
    out = {}
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(flatten(value, path))
        else:
            out[path] = value
    return out


class TestTranslations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.en = flatten(json.loads((COMP / "translations" / "en.json").read_text()))

    def test_strings_matches_en(self):
        strings = flatten(json.loads((COMP / "strings.json").read_text()))
        self.assertEqual(strings, self.en)

    def test_all_languages_complete(self):
        for lang in LANGS:
            with self.subTest(lang=lang):
                data = json.loads(
                    (COMP / "translations" / f"{lang}.json").read_text()
                )
                flat = flatten(data)
                self.assertEqual(set(flat), set(self.en))
                for key, value in flat.items():
                    self.assertIsInstance(value, str, key)
                    self.assertTrue(value.strip(), f"{lang} {key} empty")
                    self.assertEqual(
                        sorted(re.findall(r"\{[^}]+\}", value)),
                        sorted(re.findall(r"\{[^}]+\}", self.en[key])),
                        f"{lang} {key} placeholders",
                    )

    def test_entity_translation_keys_exist(self):
        strings = json.loads((COMP / "strings.json").read_text())
        used = set()
        for py in COMP.glob("*.py"):
            used.update(
                re.findall(r'_attr_translation_key = "([^"]+)"', py.read_text())
            )
            used.update(
                re.findall(r'"(?:up|down|left|right|zoomIn|zoomOut|home)": "(ptz_[^"]+)"', py.read_text())
            )
        defined = {
            key
            for platform in strings["entity"].values()
            for key in platform
        }
        self.assertTrue(used, "no translation keys found in code")
        self.assertEqual(used - defined, set())

    def test_services_translated(self):
        strings = json.loads((COMP / "strings.json").read_text())
        self.assertEqual(len(strings["services"]), 16)
        for svc, entry in strings["services"].items():
            self.assertTrue(entry["name"], svc)
            self.assertTrue(entry["description"], svc)
            # clear_settings_backup takes no fields.
            self.assertTrue(entry["fields"] or svc == "clear_settings_backup", svc)


if __name__ == "__main__":
    unittest.main()
