"""Static and isolated checks for the DeepSeek Harness bundle."""
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "adapters" / "dsh"


class DshAdapterTests(unittest.TestCase):
    def test_bundle_manifest_and_resources_are_complete(self):
        manifest = json.loads((ADAPTER / "package.json").read_text())
        self.assertEqual(manifest["engines"]["dsh"], "^0.3.0-rc.5")
        for name in ("index.js", "cordis.patch.yml", "README.md", "icon.svg", "locale/en.json", "locale/zh.json"):
            self.assertTrue((ADAPTER / name).is_file(), name)

    def test_bundle_requires_native_approval_without_credentials(self):
        source = (ADAPTER / "index.js").read_text()
        self.assertIn("ctx.approval.request", source)
        self.assertIn("outcome === \"allowed-once\"", source)
        self.assertNotIn("app_secret", source)
        self.assertNotIn("access_token", source)
        self.assertNotIn("process.stdin", source)

    def test_native_status_and_review(self):
        test = ADAPTER / "test_status.mjs"
        result = subprocess.run(["node", "--test", str(test)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_javascript_parses(self):
        result = subprocess.run(["node", "--check", str(ADAPTER / "index.js")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
