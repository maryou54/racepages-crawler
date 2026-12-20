"""date_after: on a page that lists several races, each date must follow its own race's word (added Dec 2,
2026). No network access."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import racepages_worker as w  # noqa: E402
from event_worker_common import Settings  # noqa: E402

# As written on pinkathon.life (Dec 2, 2026), one city and its date after another.
CITIES = [("Mumbai", "20th December 2026"), ("Kochi", "10th January 2027"), ("Bengaluru", "24th January 2027"),
          ("Hyderabad", "31st January 2027"), ("Ahmedabad", "28th February 2027"), ("Delhi", "7th March 2027"),
          ("Pune", "21st March 2027"), ("Kolkata", "4th April 2027"), ("Guwahati", "18th April 2027"),
          ("Chennai", "1st August 2027"), ("Jaipur", "12th September 2027"), ("Varanasi", "26th September 2027")]
LIST_HTML = ("<html><body><h1>Pinkathon</h1><p>India's biggest women's run will be conducted in 12 cities</p>"
             + "".join(f"<div><h3>{c}</h3><p>{d}</p></div>" for c, d in CITIES) + "</body></html>")
TEXT = w.page_text(LIST_HTML)


class DateFollowsTests(unittest.TestCase):
    def test_each_city_gets_its_own_date(self):
        expected = {"mumbai": "2026-12-20", "kochi": "2027-01-10", "delhi": "2027-03-07", "pune": "2027-03-21",
                    "kolkata": "2027-04-04", "chennai": "2027-08-01", "varanasi": "2027-09-26"}
        for city, iso in expected.items():
            self.assertTrue(w.date_follows(TEXT, iso, city), city)

    def test_the_next_city_on_the_list_does_not_count(self):
        self.assertFalse(w.date_follows(TEXT, "2027-03-21", "delhi"))     # Pune's date, written right after Delhi's
        self.assertFalse(w.date_follows(TEXT, "2027-04-18", "kolkata"))   # Guwahati's
        self.assertFalse(w.date_follows(TEXT, "2027-01-10", "mumbai"))    # Kochi's
        self.assertTrue(w.shows_date(TEXT, "2027-03-21"))                 # the plain check would have passed it

    def test_a_date_before_the_word_does_not_count(self):
        text = w.page_text("<p>10 January 2027</p><p>Durbar Hall Ground, Kochi</p><p>Register now</p>")
        self.assertFalse(w.date_follows(text, "2027-01-10", "kochi"))

    def test_other_ways_of_writing_it(self):
        self.assertTrue(w.date_follows(w.page_text("<span>DELHI</span> <span>13th-14th Feb 2027</span>"), "2027-02-13", "delhi"))
        self.assertTrue(w.date_follows(w.page_text("<p>Kolkata: Sunday, April 4, 2027</p>"), "2027-04-04", "kolkata"))
        self.assertTrue(w.date_follows(w.page_text("<p>Pune - 21/03/2027</p>"), "2027-03-21", "pune"))
        self.assertFalse(w.date_follows(w.page_text("<p>Pune marathon 2027</p>"), "2027-03-21", "pune"))


class CrawlTests(unittest.TestCase):
    def test_crawl_uses_date_after(self):
        races = [{"id": "pinkathon-delhi-2027", "name": "Pinkathon Delhi 2027", "url": "https://pinkathon.example/",
                  "city": "Delhi", "start_date": "2027-03-07", "event_type": "other", "date_after": "delhi"},
                 {"id": "pinkathon-pune-2027", "name": "Pinkathon Pune 2027", "url": "https://pinkathon.example/",
                  "city": "Pune", "start_date": "2027-03-07", "event_type": "other", "date_after": "pune"}]
        settings = Settings("racepages", "India race pages", "RACEPAGES", include_past=False, date_from="2026-12-01",
                            date_to="2028-12-31", retry_limit=0, sleep_seconds=0.0, max_events_per_run=500)
        logs = []
        with tempfile.TemporaryDirectory() as d, patch("event_worker_common.today", return_value="2026-12-01"):
            page, listing = Path(d) / "list.html", Path(d) / "races.json"
            page.write_text(LIST_HTML, encoding="utf-8")
            listing.write_text(json.dumps({"races": races}), encoding="utf-8")
            events = w.crawl(settings, logs.append, {r["id"]: page for r in races}, listing)
        self.assertEqual([e["source_id"] for e in events], ["racepages-pinkathon-delhi-2027"])
        self.assertIn("Skipped pinkathon-pune-2027: confirmed date no longer on the page", "\n".join(logs))

    def test_empty_date_after_stops_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "races.json"
            p.write_text(json.dumps({"races": [{"id": "x", "name": "X", "url": "https://x.in", "city": "Pune",
                                                "start_date": "2027-01-01", "date_after": " "}]}))
            with self.assertRaises(ValueError):
                w.load_list(p)


if __name__ == "__main__":
    unittest.main()
