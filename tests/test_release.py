"""Distribution metadata must describe the dashboard that ships with it."""
import json
from pathlib import Path
import re
import unittest


class ReleaseTest(unittest.TestCase):
    def test_plugin_version_matches_bundled_dashboard(self):
        root = Path(__file__).resolve().parents[1]
        dashboard = json.loads((root / "dashboard/manifest.json").read_text(encoding="utf-8"))
        manifest = (root / "plugin.yaml").read_text(encoding="utf-8")
        version = re.search(r'(?m)^version: *"?([0-9]+[.][0-9]+[.][0-9]+)"? *$', manifest)
        self.assertIsNotNone(version)
        self.assertEqual(version.group(1), dashboard["version"])
        self.assertTrue((root / "dashboard" / dashboard["entry"]).is_file())
