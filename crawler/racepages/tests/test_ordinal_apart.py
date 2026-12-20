"""A day written with its suffix set apart: "3 rd January 2027" (lssports.in) or "7<sup>th</sup> November 2027"
(added Dec 17, 2026). No network access."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import racepages_worker as w  # noqa: E402


class SuffixApartTests(unittest.TestCase):
    def test_suffix_after_a_space(self):
        text = w.page_text("<p>📅 Date: Sunday, 3 rd January 2027</p>")
        self.assertTrue(w.shows_date(text, "2027-01-03"))
        self.assertFalse(w.shows_date(text, "2027-01-30"))

    def test_suffix_in_its_own_tag(self):
        self.assertTrue(w.shows_date(w.page_text("<h2>7<sup>th</sup> November 2027</h2>"), "2027-11-07"))

    def test_words_starting_with_th_are_left_alone(self):
        self.assertIn("5 the", w.page_text("<p>5 the hills</p>"))


if __name__ == "__main__":
    unittest.main()
