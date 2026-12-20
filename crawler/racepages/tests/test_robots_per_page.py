"""robots.txt is applied to each race page's own address (added Dec 2, 2026). No network access."""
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

PAGE = "<html><body><h1>{name}</h1><p>Race day: 14 February 2027</p></body></html>"
RACES = [{"id": "open-hill-run-2027", "name": "Open Hill Run 2027", "url": "https://races.example/open/hill",
          "city": "Pune", "start_date": "2027-02-14"},
         {"id": "closed-valley-run-2027", "name": "Closed Valley Run 2027", "url": "https://races.example/private/valley",
          "city": "Pune", "start_date": "2027-02-14"}]


class FakeHttp:
    def __init__(self, settings):
        pass

    def request(self, url, **kw):
        return 200, PAGE.format(name="Open Hill Run" if "/open/" in url else "Closed Valley Run"), {}


class RobotsPerPageTests(unittest.TestCase):
    def test_every_page_is_checked_not_only_the_first_on_a_website(self):
        checked = []

        def robots(settings, origin, url):
            checked.append(url)
            return "/private/" not in url, 0.0, "robots checked"

        settings = Settings("racepages", "India race pages", "RACEPAGES", include_past=False, date_from="2026-12-01",
                            date_to="2028-12-31", retry_limit=0, sleep_seconds=0.0, max_events_per_run=500)
        logs = []
        with tempfile.TemporaryDirectory() as d, patch.object(w, "robots_allows", side_effect=robots), \
                patch.object(w, "HttpClient", FakeHttp), patch.object(w.time, "sleep"), \
                patch("event_worker_common.today", return_value="2026-12-01"):
            path = Path(d) / "races.json"
            path.write_text(json.dumps({"races": RACES}), encoding="utf-8")
            events = w.crawl(settings, logs.append, None, path)
        self.assertEqual([e["source_id"] for e in events], ["racepages-open-hill-run-2027"])
        self.assertEqual(checked, [r["url"] for r in RACES])
        self.assertIn("Skipped closed-valley-run-2027: robots.txt does not allow it", "\n".join(logs))


if __name__ == "__main__":
    unittest.main()
