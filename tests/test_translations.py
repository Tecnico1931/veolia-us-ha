"""Validate manifest, hacs.json, translations, and Python syntax across integration."""
from __future__ import annotations

import json
import py_compile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "veolia_us"


class TestPackagingAndTranslations(unittest.TestCase):
    def test_manifest_and_hacs_json(self) -> None:
        manifest = json.loads((COMP / "manifest.json").read_text(encoding="utf-8"))
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["domain"], "veolia_us")
        self.assertTrue(manifest["config_flow"])
        self.assertIn("recorder", manifest["dependencies"])
        self.assertEqual(manifest["requirements"], [])
        self.assertEqual(hacs["country"], ["us"])

    def test_strings_match_english_translations(self) -> None:
        strings = json.loads((COMP / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((COMP / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(strings, en)

    def test_all_python_files_compile(self) -> None:
        for py_file in sorted(COMP.glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)
        for py_file in sorted((ROOT / "scripts").glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)


if __name__ == "__main__":
    unittest.main()
