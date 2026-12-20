"""Organizers in races.json (added Dec 2, 2026). No network access."""
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import racepages_worker as w  # noqa: E402
from event_worker_common import Settings  # noqa: E402

SETTINGS_BASE = dict(include_past=False, date_from="2026-12-01", date_to="2028-12-31", retry_limit=0,
                     sleep_seconds=0.5, max_events_per_run=500)


class OrganizerTests(unittest.TestCase):
    def test_organizers_fit_the_platform(self):
        for race in w.load_list():
            organizer = race.get("organizer")
            if organizer is None:
                continue
            self.assertTrue(organizer.strip(), race["id"])
            self.assertLessEqual(len(organizer), 180, race["id"])  # the platform refuses a longer organizer_name
            self.assertFalse(re.search(r"@|https?://|\+?\d[\d\s-]{8,}", organizer), race["id"])  # no contact details

    def test_organizer_is_sent_only_when_listed(self):
        races = {r["id"]: r for r in w.load_list()}
        settings = Settings("racepages", "India race pages", "RACEPAGES", **SETTINGS_BASE)
        with_org = w.build_event(races["kozhikode-marathon-2027"], settings)
        self.assertEqual(with_org["organizer_name"], "Mathrubhumi")
        without = w.build_event(races["powai-run-2027"], settings)
        self.assertNotIn("organizer_name", without)


if __name__ == "__main__":
    unittest.main()
