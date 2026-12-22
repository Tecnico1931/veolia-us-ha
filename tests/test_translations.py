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
        self.assertIn("update_session", strings.get("services", {}))

    def test_browser_extension_manifest_and_assets(self) -> None:
        ext_dir = ROOT / "browser_extension"
        ext_manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        ff_manifest = json.loads((ext_dir / "manifest.firefox.json").read_text(encoding="utf-8"))
        self.assertEqual(ext_manifest["manifest_version"], 3)
        self.assertIn("cookies", ext_manifest["permissions"])
        self.assertEqual(ff_manifest["manifest_version"], 3)
        self.assertLessEqual(len(ff_manifest["name"]), 45)
        self.assertEqual(ff_manifest["version"], ext_manifest["version"])
        self.assertIn("gecko", ff_manifest.get("browser_specific_settings", {}))
        self.assertEqual(
            ff_manifest["browser_specific_settings"]["gecko"].get("data_collection_permissions"),
            {"required": ["none"]},
        )
        self.assertEqual(ff_manifest["background"]["scripts"], ["background.js"])
        self.assertTrue((ext_dir / "popup.html").is_file())
        self.assertTrue((ext_dir / "popup.js").is_file())
        self.assertTrue((ext_dir / "background.js").is_file())
        self.assertTrue((ext_dir / "icons" / "icon128.png").is_file())
        self.assertTrue((ext_dir / "icons" / "icon256.png").is_file())

    def test_normalize_service_cookies(self) -> None:
        from custom_components.veolia_us import normalize_service_cookies

        cookies, ua = normalize_service_cookies(
            {"SSESS123": "abc", "cf_clearance": "xyz"},
            "Mozilla/5.0 Test",
        )
        self.assertEqual(cookies, {"SSESS123": "abc", "cf_clearance": "xyz"})
        self.assertEqual(ua, "Mozilla/5.0 Test")

        cookies2, ua2 = normalize_service_cookies(
            "curl 'https://mywater.veolia.us/account-summary' -H 'user-agent: UA2' -b 'SSESS1=v1'"
        )
        self.assertEqual(cookies2, {"SSESS1": "v1"})
        self.assertEqual(ua2, "UA2")

    def test_all_python_files_compile(self) -> None:
        for py_file in sorted(COMP.glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)
        for py_file in sorted((ROOT / "scripts").glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)


if __name__ == "__main__":
    unittest.main()
