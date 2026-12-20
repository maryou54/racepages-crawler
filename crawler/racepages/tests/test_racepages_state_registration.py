"""State (`province`) and registration link (`registration_url`): sent only when the source states them (Dec 2026)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import racepages_worker as w  # noqa: E402
from event_worker_common import Settings  # noqa: E402

RACES = [
    {"id": "agra-run-2027", "name": "Agra Run 2027", "url": "https://example.org/agra-run", "city": "Agra",
     "start_date": "2027-02-14", "event_type": "other"},
    {"id": "delhi-run-2027", "name": "Delhi Run 2027", "url": "https://example.org/delhi-run/register", "city": "Delhi",
     "start_date": "2027-02-14", "event_type": "other"},
    {"id": "pune-run-2027", "name": "Pune Run 2027", "url": "https://konfhub.com/pune-run-2027", "city": "Pune",
     "start_date": "2027-02-14", "event_type": "other"},
]
PAGES = {
    "agra-run-2027": "<h1>Agra Run 2027</h1><p>14 February 2027. Venue: Taj Nature Walk, Agra, Uttar Pradesh 282001</p>",
    "delhi-run-2027": "<h1>Delhi Run 2027</h1><p>14 February 2027, JLN Stadium</p><a href='#'>Register</a>",
    "pune-run-2027": "<h1>Pune Run 2027</h1><p>14 February 2027, Pune. Organised by Delhi Public School</p>",
}


def crawl():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "races.json").write_text(json.dumps({"races": RACES}), encoding="utf-8")
        fixtures = {}
        for key, html in PAGES.items():
            (folder / f"{key}.html").write_text(f"<html><body>{html}</body></html>", encoding="utf-8")
            fixtures[key] = folder / f"{key}.html"
        settings = Settings("racepages", "India race pages", "RACEPAGES", include_past=True, date_from="2026-01-01",
                            date_to="2028-12-31", retry_limit=0, sleep_seconds=0.5, max_events_per_run=500)
        return {e["source_id"]: e for e in w.crawl(settings, lambda m: None, fixtures, folder / "races.json")}


class StateAndLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.events = crawl()

    def test_state_from_the_race_page_or_a_city_that_is_one(self):
        self.assertEqual(self.events["racepages-agra-run-2027"]["province"], "Uttar Pradesh")  # "Agra, Uttar Pradesh"
        self.assertEqual(self.events["racepages-delhi-run-2027"]["province"], "Delhi")
        self.assertNotIn("province", self.events["racepages-pune-run-2027"])

    def test_link_when_the_race_page_is_where_people_register(self):
        self.assertEqual(self.events["racepages-delhi-run-2027"]["registration_url"], "https://example.org/delhi-run/register")
        self.assertEqual(self.events["racepages-pune-run-2027"]["registration_url"], "https://konfhub.com/pune-run-2027")
        self.assertNotIn("registration_url", self.events["racepages-agra-run-2027"])


if __name__ == "__main__":
    unittest.main()
