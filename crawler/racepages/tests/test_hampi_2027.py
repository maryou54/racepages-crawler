"""Go Heritage Run Hampi 2027 (Dec 5, 2026): read from its organizer's own site, goheritagerun.com, whose robots.txt
allows everything and which has no terms page."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "_shared"))

import racepages_worker as w  # noqa: E402

# The parts of goheritagerun.com that matter, as the site wrote them on Dec 5, 2026.
PAGE = ("<html><head><title>Go Heritage Run Hampi 2027</title></head><body><h1>India's most scenic run.</h1>"
        "<p>24th Jan 1st long weekend 2027</p><p>9th edition Hampi &middot; 2027</p>"
        "<p>5K Fun Run 5 km</p><p>10K Fun Run 10 km</p><p>21K Half Marathon 21.1 km</p>"
        "<footer>GHR Hampi 2027 Sunday, 24 January 2027</footer></body></html>")


class HampiTests(unittest.TestCase):
    def race(self):
        return next(r for r in w.load_list() if r["id"] == "go-heritage-run-hampi-2027")

    def test_listed(self):
        r = self.race()
        self.assertEqual((r["city"], r["start_date"], r["event_type"]), ("Hampi", "2027-01-24", "half_marathon"))
        self.assertEqual(r["distances"], ["5 km", "10 km", "21.1 km"])

    def test_page_shows_name_and_date(self):
        r, text = self.race(), w.page_text(PAGE)
        self.assertTrue(w.shows_race(text, r["name"]))
        self.assertTrue(w.shows_date(text, r["start_date"]))
        self.assertFalse(w.shows_date(text, "2027-01-25"))


if __name__ == "__main__":
    unittest.main()
