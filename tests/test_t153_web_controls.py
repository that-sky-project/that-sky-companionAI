"""Offline regressions for control-panel requests; no browser, real timers or login."""
import json
from pathlib import Path
import subprocess
import unittest


CLIENT = Path(__file__).resolve().parents[1]
NODE = next((p for p in (CLIENT / "runtime/node/node.exe",
                         CLIENT.parents[1] / "runtime-pkg/node/node.exe") if p.is_file()), None)


@unittest.skipUnless(NODE, "requires the bundled Node runtime")
class ControlPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scenario = Path(__file__).with_suffix(".cjs")
        proc = subprocess.run([str(NODE), str(scenario)], cwd=CLIENT, capture_output=True,
                              encoding="utf-8", timeout=15, check=False)
        if proc.returncode:
            raise AssertionError(proc.stderr[:1200])
        cls.result = json.loads(proc.stdout)

    def test_timeout_covers_backend(self):
        for endpoint, seconds in (("accounts/select", 45), ("accounts/delete", 195),
                                  ("accounts/remark", 195), ("renew", 390)):
            with self.subTest(endpoint=endpoint):
                self.assertGreater(self.result["timing"]["/xiaoguang/" + endpoint], seconds * 1000)
        self.assertGreater(self.result["wizard"][0]["timer"], 45000)

    def test_recover_friends(self):
        calls = self.result["wizard"]
        self.assertEqual(calls[1]["url"], "/renew")
        self.assertEqual(calls[1]["data"], {})
        self.assertGreater(calls[1]["timer"], 390000)
        self.assertEqual([row["url"] for row in calls[2:]], ["/friends"])

    def test_one_trigger_save_before_and_after_persona_changes(self):
        self.assertEqual(self.result["trigger"], [["a", 1, 1], ["b", 1, 1], ["a", 1, 1]])

    def test_original_panel_link_survives_navigation_setup(self):
        self.assertTrue(self.result["original"])


if __name__ == "__main__":
    unittest.main()
