"""Two races added Dec 7, 2026: STAUFF India Pargad Heritage Run 2027 (Evently) and
Baramati Power Marathon 2027 (bpmorg.com, the organizer's own site)."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "_shared"))

import racepages_worker as w  # noqa: E402

# The parts of the pages that matter, as they showed them on Dec 7, 2026.
STAUFF_PAGE = ("<html><body><h1>STAUFF India Pargad Heritage Run 2027</h1><p>06 'Jun 27 | 05:00 (IST)</p>"
               "<p>Pargad Fort, Mirwel Village, Kolhapur, Maharashtra, India</p><p>21.1 KM Jungle Half Marathon</p>"
               "<p>10 KM Jungle Dream Run</p><p>5 KM Joy of Jungle Run</p><p>Sunday, 6 June 2027</p>"
               "<p>OutPlay Sports Foundation</p></body></html>")
STAUFF_LIST = ("<html><body><div>Gavilgad Fort Run 2026 20 Dec 2026 05:00 Gavailgad Fort, Amravati Free</div>"
               "<div>STAUFF India Pargad Heritage Run 2027 6 Jun 2027 \u00b7 05:00 Pargad Fort, Mirwel Village, Kolhapur, "
               "Maharashtra, India Free</div><div>Another Run 2027 19 Sep 2027 06:00</div></body></html>")
BARAMATI_PAGE = ("<html><head><title>Baramati Power Marathon</title></head><body><h2>Season 5 - Coming soon!</h2>"
                 "<p>S5 : Coming up next</p><p>Event Date</p><p>28 November 2027</p><p>Start Point</p>"
                 "<p>Railway Ground, Baramati.</p><p>5K 10K 21K 42K</p></body></html>")


class Dec7RacesTests(unittest.TestCase):
    def race(self, rid):
        return next(r for r in w.load_list() if r["id"] == rid)

    def test_stauff(self):
        r = self.race("stauff-india-pargad-heritage-run-2027")
        self.assertEqual((r["city"], r["start_date"], r["event_type"]), ("Kolhapur", "2027-06-06", "half_marathon"))
        if r.get("date_after"):  # Evently's event list: the date right after this race counts, not the others
            text = w.page_text(STAUFF_LIST)
            self.assertTrue(w.shows_race(text, r["name"]))
            self.assertTrue(w.date_follows(text, r["start_date"], r["date_after"]))
            self.assertFalse(w.date_follows(text, "2027-09-19", r["date_after"]))
        else:
            text = w.page_text(STAUFF_PAGE)
            self.assertTrue(w.shows_race(text, r["name"]))
            self.assertTrue(w.shows_date(text, r["start_date"]))
            self.assertFalse(w.shows_date(text, "2027-06-07"))

    def test_baramati(self):
        r = self.race("baramati-power-marathon-2027")
        self.assertEqual((r["city"], r["start_date"], r["event_type"]), ("Baramati", "2027-11-28", "marathon"))
        text = w.page_text(BARAMATI_PAGE)
        self.assertTrue(w.shows_race(text, r["name"]))
        self.assertTrue(w.shows_date(text, r["start_date"]))
        self.assertFalse(w.shows_date(text, "2027-11-29"))


if __name__ == "__main__":
    unittest.main()
