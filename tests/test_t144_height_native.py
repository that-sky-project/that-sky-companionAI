"""0.16.9 outfit height codec; no fixture, GUI or account needed."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "bot"))
import stand_height as H


class HeightCodecTests(unittest.TestCase):
    def test_known_capture(self):
        pair = (-0.20272023660052174, 0.05685115757429626)
        self.assertEqual(H.encode_codes(*pair), (118, 161))
        self.assertEqual(H.estimate(*pair), H.Fit(98, 141))

    def test_zero_is_not_zero_code(self):
        self.assertEqual(H.encode_codes(0., 0.), (127, 159))
        self.assertEqual(H.decode_codes(0, 0), (-3., -5.))
        self.assertEqual(H.decode_codes(127, 159), (0., 0.))
        self.assertEqual(H.decode_codes(255, 255), (3., 3.))

    def test_quantizer_clamp_and_half_up(self):
        self.assertEqual(H.encode_codes(-50., -50.), (0, 0))
        self.assertEqual(H.encode_codes(50., 50.), (255, 255))
        self.assertEqual(H.encode_codes(-1.5, -2.5), (64, 80))
        self.assertEqual(H.encode_codes(3 / 256, 3 / 192), (128, 160))
        self.assertEqual(H.encode_codes(3 / 256 - .0001, 3 / 192 - .0001), (127, 159))
        self.assertEqual(H.encode_codes(1.5, 1.5), (191, 207))

    def test_float32_thresholds_not_float64(self):
        # Negative half-steps; float32 loads erase the tiny downward difference.
        self.assertEqual(H.encode_codes(-1.50000001, -2.50000001), (64, 80))

    def test_all_representatives_round_trip(self):
        for c in range(256):
            self.assertEqual(H.encode_codes(*H.decode_codes(c, c)), (c, c))

    def test_bad_bytes_or_nonfinite_inputs(self):
        for c in (256, -1, True, 3.2):
            with self.assertRaises(ValueError):
                H.decode_codes(127, c)
        with self.assertRaises(ValueError):
            H.encode_codes(float("nan"), 1.)

    def test_four_decoded_anchors(self):
        for h, s, height, scale, feet, torso in (
            (0, 158, -3., -5/159, 114, 159),
            (118, 161, -27/127, .0625, 98, 141),
            (142, 156, 45/128, -15/159, 96, 141),
            (205, 160, 234/128, 1/32, 85, 143),
        ):
            with self.subTest(h=h, s=s):
                ah, asc = H.decode_codes(h, s)
                self.assertAlmostEqual(ah, height, delta=3e-7)
                self.assertAlmostEqual(asc, scale, delta=3e-7)
                self.assertEqual(H.estimate(height, scale), H.Fit(feet, torso))


if __name__ == "__main__":
    unittest.main()
