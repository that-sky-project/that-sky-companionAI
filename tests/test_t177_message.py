"""T177: keep prop catalog diagnostics out of seat replies."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "bot"))
import seat_feedback


class SeatFeedbackTests(unittest.TestCase):
    def test_missing_prop_assets_suggest_install_repair(self):
        reason = seat_feedback.failure_code("walk_rejected", "seat_prop_assets_unavailable")
        self.assertEqual(reason, "seat_prop_assets_unavailable")
        for failure in (reason, {"reason": reason, "detail": "INTERNAL_catalog_path"}):
            with self.subTest(failure=failure):
                text = seat_feedback.message(failure)
                self.assertIn("重新安装或修复安装", text)
                self.assertNotIn(reason, text)
                self.assertNotIn("INTERNAL", text)
                self.assertLessEqual(len(text), 30)

    def test_other_failures_do_not_suggest_repair(self):
        for reason in ("seat_taken", "seat_approach_geometry_missing", "seat_prop_changed"):
            with self.subTest(reason=reason):
                self.assertNotIn("重新安装", seat_feedback.message(reason))
