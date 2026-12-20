"""State (`province`) and registration link (`registration_url`): sent only when the source states them (Dec 2026)."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import marathontracks_worker as w  # noqa: E402
from event_worker_common import Settings  # noqa: E402

HTML = (HERE / "samples" / "detail_harbour-half-2099.html").read_text(encoding="utf-8")
URL = f"{w.BASE}/details.php?slug=harbour-half-2099"
BUTTON = '<a class="btn" href="https://www.marathontracks.com/go.php?id=322">Register on official site →</a>'


def event_of(html):
    settings = Settings(w.SOURCE_KEY, w.SOURCE_NAME, w.ENV_PREFIX, sleep_seconds=0.0, include_past=True,
                        date_from="2000-01-01", date_to="2100-12-31")
    event, why = w.to_event(w.parse_detail(html), w.Candidate("harbour-half-2099", URL), settings)
    assert event, why
    return event


class StateAndLinkTests(unittest.TestCase):
    def test_state_from_the_location_card(self):
        self.assertIn("<div>Maharashtra, India</div>", HTML)
        self.assertEqual(event_of(HTML)["province"], "Maharashtra")
        self.assertNotIn("province", event_of(HTML.replace("<div>Maharashtra, India</div>", "<div>India</div>")))

    def test_link_from_the_register_on_official_site_button(self):
        event = event_of(HTML.replace("</body>", BUTTON + "</body>"))
        self.assertEqual(event["registration_url"], "https://www.marathontracks.com/go.php?id=322")

    def test_a_malformed_button_address_is_skipped_not_fatal(self):
        bad = '<a href="http://[go.php?id=1">Register on official site →</a>'
        event = event_of(HTML.replace("</body>", bad + "</body>"))
        self.assertNotIn("registration_url", event)
        self.assertEqual(event["province"], "Maharashtra")

    def test_no_link_without_the_button(self):
        self.assertNotIn("registration_url", event_of(HTML))
        other = '<a href="details.php?slug=x">Pune Marathon Registration closed</a>'
        self.assertNotIn("registration_url", event_of(HTML.replace("</body>", other + "</body>")))


if __name__ == "__main__":
    unittest.main()
