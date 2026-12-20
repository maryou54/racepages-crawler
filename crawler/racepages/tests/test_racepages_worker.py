"""Offline tests for the race pages worker. samples/agra.html is the text shown on the real Agra Taj Half
Marathon page (runnersduniya.com, Dec 1, 2026); moved.html is a made-up page for a race whose date changed."""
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

S = HERE / "samples"
TODAY = patch("event_worker_common.today", return_value="2026-12-01")


def setUpModule():
    TODAY.start()


def tearDownModule():
    TODAY.stop()


def settings(**kw):
    base = dict(include_past=False, date_from="2026-12-01", date_to="2028-12-31", retry_limit=0, sleep_seconds=0.5,
                max_events_per_run=500)
    base.update(kw)
    return Settings("racepages", "India race pages", "RACEPAGES", **base)


def run(log=None):
    fixtures = {"agra-taj-half-marathon-2027": S / "agra.html", "moved-race": S / "moved.html"}
    return w.crawl(settings(), log or (lambda m: None), fixtures, S / "races_test.json")


class CrawlTests(unittest.TestCase):
    def test_only_races_whose_page_still_shows_the_date(self):
        logs = []
        events = run(logs.append)
        self.assertEqual([e["source_id"] for e in events], ["racepages-agra-taj-half-marathon-2027"])
        text = "\n".join(logs)
        self.assertIn("moved-race: confirmed date no longer on the page", text)
        self.assertIn("gone-race: page gone", text)

    def test_event_fields(self):
        e = run()[0]
        self.assertEqual((e["name_en"], e["city"], e["start_date"], e["end_date"]),
                         ("Agra Taj Half Marathon 2027", "Agra", "2027-02-14", "2027-02-14"))
        self.assertEqual(e["distance"], ["3 km", "5 km", "10 km", "21.0975 km"])
        self.assertEqual((e["event_type"], e["status"], e["country_code"]), ("half_marathon", "draft", "IN"))
        self.assertIn("date-confirmed-on-page", e["tags"])


class DateTests(unittest.TestCase):
    def test_date_forms(self):
        for written in ["14 feb 2027", "14th february, 2027", "February 14, 2027", "14-02-2027", "14/02/2027",
                        "2027-02-14", "sunday 14 feb 2027"]:
            self.assertTrue(w.shows_date(w.page_text(f"<p>{written}</p>"), "2027-02-14"), written)
        self.assertFalse(w.shows_date(w.page_text("<p>21 March 2027</p>"), "2027-02-14"))
        self.assertFalse(w.shows_date(w.page_text("<p>14 feb 2026</p>"), "2027-02-14"))

    def test_ranges_and_jsonld(self):
        self.assertTrue(w.shows_date(w.page_text("<p>23 – 28 August 2027</p>"), "2027-08-23"))
        self.assertTrue(w.shows_date(w.page_text("<p>27-28 November 2027</p>"), "2027-11-27"))
        html = '<script type="application/ld+json">{"@type":"Event","startDate":"2027-06-26T22:30:00Z"}</script>'
        self.assertEqual(w.jsonld_dates(html), {"2027-06-27"})  # 4:00 am IST on 27 June

    def test_series_pages(self):
        # as written on hyrox.com/event/hyrox-noida/ and theyoddharace.com (Dec 1, 2026)
        self.assertTrue(w.shows_date(w.page_text("<p>15. Jan. 2027– 17. Jan. 2027</p>"), "2027-01-15"))
        self.assertTrue(w.shows_date(w.page_text("<span>DELHI</span> <span>13th-14th Feb 2027</span>"), "2027-02-13"))
        self.assertTrue(w.shows_date(w.page_text("<span>CHANDIGARH</span> <span>30th Jan 2027</span>"), "2027-01-30"))
        self.assertFalse(w.shows_date(w.page_text("<p>15. Jan. 2026</p>"), "2027-01-15"))

    def test_race_name_must_be_on_the_page(self):
        self.assertTrue(w.shows_race("agra taj half marathon 2027", "Agra Taj Half Marathon 2027"))
        self.assertFalse(w.shows_race("goa river marathon", "Agra Taj Half Marathon 2027"))


class ListTests(unittest.TestCase):
    def test_bad_entries_stop_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "races.json"
            p.write_text(json.dumps({"races": [{"id": "x", "name": "X", "url": "https://x.in"}]}))
            with self.assertRaises(ValueError):
                w.load_list(p)
            p.write_text(json.dumps({"races": [{"id": "x", "name": "X", "url": "https://x.in", "city": "Pune",
                                                "start_date": "2027-01-01", "event_type": "swimming"}]}))
            with self.assertRaises(ValueError):
                w.load_list(p)

    def test_the_shipped_list_is_valid(self):
        if w.LIST_FILE.exists():
            w.load_list()


if __name__ == "__main__":
    unittest.main()
