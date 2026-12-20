"""State (`province`) and registration link (`registration_url`): sent only when the source states them (Dec 2026)."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import marathonmitra_worker as w  # noqa: E402
from event_worker_common import Settings  # noqa: E402

SAMPLES = HERE / "samples"


def page(name):
    return (SAMPLES / name).read_text(encoding="utf-8")


def event_of(name):
    html = page(name)
    ld = w.find_sports_event(html)
    return w.map_event(ld, ld.get("url") or "https://www.marathonmitra.com/events/sample-race", w.extract_about_text(html))


class StateTests(unittest.TestCase):
    def test_state_named_in_the_page_address(self):
        self.assertEqual(event_of("event_mussoorie.html")["province"], "Uttarakhand")
        self.assertEqual(event_of("event_brute_basar.html")["province"], "Arunachal Pradesh")  # "Basar, Arunachal Pradesh, India"

    def test_no_state_when_the_address_names_none(self):
        self.assertNotIn("province", event_of("event_jbg_kolkata.html"))  # "Red Road, Maidan, Kolkata"


class RegistrationLinkTests(unittest.TestCase):
    def test_link_from_the_register_button(self):
        self.assertEqual(w.registration_link(page("event_mussoorie.html")),
                         "https://www.citywoofer.com/e/mussoorie-ultra-2nd-edition")
        self.assertEqual(w.registration_link(page("event_baramati.html")), "https://konfhub.com/baramati-power-marathon2026")

    def test_no_link_without_one_full_address(self):
        self.assertEqual(w.registration_link("<html><body>No button</body></html>"), "")
        self.assertEqual(w.registration_link('<a href="/events/x" aria-label="Register for event">Register</a>'), "")
        two = ('<a href="https://a.example/x" aria-label="Register for event">R</a>'
               '<a href="https://b.example/y" aria-label="Register for event">R</a>')
        self.assertEqual(w.registration_link(two), "")
        same = '<a href="https://a.example/x" aria-label="Register for event">R</a>' * 2
        self.assertEqual(w.registration_link(same), "https://a.example/x")

    def test_the_crawl_sends_it(self):
        url = "https://marathonmitra.com/events/mussoorie-ultra-2nd-edition-2026"
        http_pages = {w.SITEMAP_URL: f"<urlset><url><loc>{url}</loc></url></urlset>", url: page("event_mussoorie.html")}

        class FakeHttp:
            def get_text(self, address):
                if address not in http_pages:
                    raise RuntimeError("HTTP 404")
                return http_pages[address]

        saved = w.robots_allows, w.read_robots_rules
        w.robots_allows = lambda *a: (True, 0.0, "robots checked")
        w.read_robots_rules = lambda http: ""
        try:
            settings = Settings("marathonmitra", "MarathonMitra", "MARATHONMITRA", date_from="2000-01-01",
                                date_to="2099-12-31", include_past=True, max_events_per_run=50, sleep_seconds=0)
            events = w.crawl(settings, lambda m: None, http=FakeHttp())
        finally:
            w.robots_allows, w.read_robots_rules = saved
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["registration_url"], "https://www.citywoofer.com/e/mussoorie-ultra-2nd-edition")
        self.assertEqual(events[0]["province"], "Uttarakhand")


if __name__ == "__main__":
    unittest.main()
