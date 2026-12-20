"""robots.txt is read once per run and every page the run reads is checked against it. Offline, no network."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent.parent / "_shared")]

import marathonmitra_worker as mm  # noqa: E402
from event_worker_common import Settings  # noqa: E402

FROZEN = patch("event_worker_common.today", return_value="2026-11-25")  # the races below stay upcoming
EVENTS = "https://marathonmitra.com/events/"
SECRET, OPEN = EVENTS + "members-only-run-2027", EVENTS + "open-city-run-2027"
UA = "RaceCrawler/1.0"
REAL_DISCOVER_LISTING = mm.discover_listing  # the crawl tests below replace it


def setUpModule():
    FROZEN.start()


def tearDownModule():
    FROZEN.stop()


def make_settings() -> Settings:
    return Settings(source_key="marathonmitra", source_name="MarathonMitra", env_prefix="MARATHONMITRA",
                    date_from="2000-01-01", date_to="2099-12-31", include_past=False,
                    max_events_per_run=50, sleep_seconds=0)


def event_page(name: str) -> str:
    ld = {"@type": "SportsEvent", "name": name, "startDate": "2027-03-07",
          "location": {"address": {"addressCountry": "IN", "addressLocality": "Pune"}}}
    return f'<script type="application/ld+json">{json.dumps(ld)}</script>'


class Site:
    """The fake website: canned pages, an optional robots.txt, and a record of every address read."""

    def __init__(self, robots=None, robots_error=None):
        sitemap = "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in (SECRET, OPEN)) + "</urlset>"
        self.pages = {mm.SITEMAP_URL: sitemap, SECRET: event_page("Members Only Run 2027"),
                      OPEN: event_page("Open City Run 2027")}
        if robots is not None:
            self.pages[mm.ROBOTS_URL] = robots
        self.robots_error = robots_error
        self.fetched = []

    def get_text(self, url):
        self.fetched.append(url)
        if url == mm.ROBOTS_URL and self.robots_error:
            raise RuntimeError(self.robots_error)
        if url not in self.pages:
            raise RuntimeError("HTTP 404")
        return self.pages[url]


class RobotsEveryPageTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(mm, "robots_allows", lambda *a: (True, 0.0, "robots checked")),
                  patch.object(mm, "discover_listing", lambda *a, **k: [])):
            p.start()
            self.addCleanup(p.stop)

    def crawl(self, site):
        logs = []
        events = mm.crawl(make_settings(), logs.append, http=site)
        return [e["source_url"] for e in events], logs

    def test_a_disallowed_event_page_is_not_read(self):
        site = Site("User-agent: *\nDisallow: /events/members-only\n")
        urls, logs = self.crawl(site)
        self.assertEqual(urls, [OPEN])
        self.assertNotIn(SECRET, site.fetched)
        self.assertTrue(any("robots.txt disallows the page" in line for line in logs))

    def test_robots_is_read_once_and_no_file_means_every_page_is_read(self):
        site = Site()  # no robots.txt (404): no rules
        urls, _ = self.crawl(site)
        self.assertEqual(sorted(urls), sorted([SECRET, OPEN]))
        self.assertEqual(site.fetched.count(mm.ROBOTS_URL), 1)

    def test_rules_for_other_crawlers_or_other_paths_change_nothing(self):
        for rules in ("User-agent: *\nDisallow:\n",
                      "User-agent: SomeOtherBot\nDisallow: /\n\nUser-agent: *\nDisallow:\n",
                      "User-agent: *\nDisallow: /api/\nDisallow: /_next/\n"):
            urls, _ = self.crawl(Site(rules))
            self.assertEqual(len(urls), 2, rules)

    def test_robots_that_cannot_be_read_again_stops_the_run(self):
        site = Site(robots_error="HTTP 503: down")
        with self.assertRaisesRegex(RuntimeError, "BLOCKED_ROBOTS"):
            self.crawl(site)
        self.assertEqual(site.fetched, [mm.ROBOTS_URL])  # nothing else was read

    def test_the_list_stops_at_a_page_robots_disallows(self):
        class ListSite:
            def __init__(self):
                self.fetched = []

            def get_text(self, url):
                self.fetched.append(url)
                n = int(url.rsplit("=", 1)[1])
                return f'<a href="/events/run-{n}-2027">x</a> Page {n} of 3'

        site, settings = ListSite(), make_settings()
        settings.max_pages = 50
        found = REAL_DISCOVER_LISTING(site, settings, 0.0, lambda line: None,
                                      may_read=lambda url: not url.endswith("page=2"))
        self.assertEqual(found, [EVENTS + "run-1-2027"])
        self.assertEqual(len(site.fetched), 1)

    def test_older_shared_code_uses_pythons_parser(self):
        rules = "User-agent: *\nDisallow: /events/members-only\n"
        with patch.object(mm, "robots_rules_allow", None):
            self.assertFalse(mm.page_allowed(rules, UA, SECRET))
            self.assertTrue(mm.page_allowed(rules, UA, OPEN))
            self.assertTrue(mm.page_allowed(None, UA, SECRET))


if __name__ == "__main__":
    unittest.main()
