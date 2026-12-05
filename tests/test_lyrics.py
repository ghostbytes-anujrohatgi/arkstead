import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lyrics


class LyricsParseTests(unittest.TestCase):
    def test_synced_lines_are_timed_and_sorted(self):
        text = "[00:05.00]Five\n[00:01.25]One"
        lines, synced = lyrics.parse(text)
        self.assertTrue(synced)
        self.assertEqual(lines, [[1.25, "One"], [5.0, "Five"]])

    def test_multiple_timestamps_create_repeated_lines(self):
        text = "[00:01.00][00:03.50]Same words"
        lines, synced = lyrics.parse(text)
        self.assertTrue(synced)
        self.assertEqual(lines, [[1.0, "Same words"], [3.5, "Same words"]])

    def test_metadata_is_ignored(self):
        text = "[ar:Test Artist]\n[ti:Test Title]\n[00:02.00]A lyric"
        lines, synced = lyrics.parse(text)
        self.assertEqual(lines, [[2.0, "A lyric"]])
        self.assertTrue(synced)

    def test_plain_lyrics_remove_metadata_and_leading_blank_lines(self):
        text = "\ufeff[ar:Test Artist]\n\nFirst line\nSecond line"
        lines, synced = lyrics.parse(text)
        self.assertFalse(synced)
        self.assertEqual(lines, [[None, "First line"], [None, "Second line"]])

    def test_empty_input(self):
        self.assertEqual(lyrics.parse(""), ([], False))
        self.assertEqual(lyrics.parse(None), ([], False))


if __name__ == "__main__":
    unittest.main()
