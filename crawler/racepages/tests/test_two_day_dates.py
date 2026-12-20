"""Two-day races written with '&', 'and' or 'to' (added Dec 3, 2026). No network access."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import racepages_worker as w  # noqa: E402


class TwoDayDateTests(unittest.TestCase):
    def test_two_day_races_written_with_and(self):
        # eaa-triathlon.com/events writes "2nd & 3rd Jan 2027" (Dec 2, 2026)
        for written in ["2nd & 3rd Jan 2027", "2 &amp; 3 jan 2027", "2 and 3 January 2027", "2 to 3 Jan 2027",
                        "2-3 Jan 2027"]:
            self.assertTrue(w.shows_date(w.page_text(f"<p>{written}</p>"), "2027-01-02"), written)
        self.assertFalse(w.shows_date(w.page_text("<p>12 & 13 Jan 2027</p>"), "2027-01-02"))
        self.assertFalse(w.shows_date(w.page_text("<p>2 & 3 Feb 2027</p>"), "2027-01-02"))
        self.assertTrue(w.shows_date(w.page_text("<p>29-30 May, 2027</p>"), "2027-05-29"))


if __name__ == "__main__":
    unittest.main()
