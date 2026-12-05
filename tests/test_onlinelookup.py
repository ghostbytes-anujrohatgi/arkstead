import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import onlinelookup


TOC = "1 2 30000 150 11250 22500"


class TocTests(unittest.TestCase):
    def test_track_lengths_use_leadout_and_lead_in(self):
        self.assertEqual(onlinelookup.toc_lengths(TOC), [148.0, 150.0, 100.0])

    def test_cddb_id_matches_sector_digest_and_duration(self):
        self.assertEqual(onlinelookup.cddb_id(TOC), "0b018e03")


class ScoreTests(unittest.TestCase):
    def test_matching_track_count_scores_mean_absolute_difference(self):
        candidate = {"tracks": [{"secs": 105}, {"secs": 190}]}
        self.assertEqual(onlinelookup.score(candidate, [100, 200]), 7.5)

    def test_track_count_mismatch_has_large_penalty(self):
        candidate = {"tracks": [{"secs": 100}, {"secs": 200}, {"secs": 300}]}
        self.assertEqual(onlinelookup.score(candidate, [100, 200]), 1100)


class BarcodeTests(unittest.TestCase):
    def test_valid_upc_and_ean(self):
        self.assertTrue(onlinelookup.barcode_ok("036000291452"))
        self.assertTrue(onlinelookup.barcode_ok("5901234123457"))

    def test_upc_with_leading_zero_is_a_valid_ean13(self):
        self.assertTrue(onlinelookup.barcode_ok("0036000291452"))

    def test_changed_check_digit_and_invalid_shapes_are_rejected(self):
        self.assertFalse(onlinelookup.barcode_ok("036000291453"))
        self.assertFalse(onlinelookup.barcode_ok("03600029145"))
        self.assertFalse(onlinelookup.barcode_ok("03600029145a"))
        self.assertFalse(onlinelookup.barcode_ok(""))


if __name__ == "__main__":
    unittest.main()
