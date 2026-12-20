"""robots.txt is checked for every page (Dec 4): read once per run, a disallowed page is skipped."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_shared"))

import marathontracks_worker as w  # noqa: E402


class FakeHttp:
    def __init__(self, robots_status=200, robots_text=""):
        self.robots_status, self.robots_text, self.asked = robots_status, robots_text, []

    def request(self, url):
        self.asked.append(url)
        if url.endswith("/robots.txt"):
            if isinstance(self.robots_status, Exception):
                raise self.robots_status
            return self.robots_status, self.robots_text, {}
        return 200, "<html></html>", {}


class Settings:
    user_agent = "RaceCrawler/1.0"


class PageAllowedTests(unittest.TestCase):
    def test_disallowed_page_is_refused_and_others_allowed(self):
        http = FakeHttp(200, "User-agent: *\nDisallow: /private/\n")
        self.assertFalse(w.page_allowed(http, Settings(), "https://example.org/private/race"))
        self.assertTrue(w.page_allowed(http, Settings(), "https://example.org/events/race"))

    def test_robots_txt_read_once_per_run(self):
        http = FakeHttp(200, "User-agent: *\nAllow: /\n")
        for i in range(5):
            w.page_allowed(http, Settings(), f"https://example.org/e/{i}")
        self.assertEqual(sum(u.endswith("/robots.txt") for u in http.asked), 1)

    def test_no_robots_txt_means_no_rules(self):
        self.assertTrue(w.page_allowed(FakeHttp(404, ""), Settings(), "https://example.org/anything"))

    def test_robots_txt_unreachable_stops(self):
        with self.assertRaises(Exception):
            w.page_allowed(FakeHttp(503, ""), Settings(), "https://example.org/e/1")
        with self.assertRaises(Exception):
            w.page_allowed(FakeHttp(OSError("timed out")), Settings(), "https://example.org/e/1")

    def test_rules_for_our_user_agent(self):
        http = FakeHttp(200, "User-agent: RaceCrawler\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
        self.assertFalse(w.page_allowed(http, Settings(), "https://example.org/e/1"))


if __name__ == "__main__":
    unittest.main()
