"""Fees and registration status from the page's own words (added Dec 2, 2026). No network access."""
import datetime as dt
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared")]
import marathonmitra_worker as mm  # noqa: E402

SAMPLES = HERE / "samples"
DEC_2 = dt.date(2026, 12, 2)


def about(name: str) -> str:
    return mm.extract_about_text((SAMPLES / f"event_{name}.html").read_text(encoding="utf-8"))


class FeeTests(unittest.TestCase):
    def test_discounted_prices_are_the_prices(self):
        fees = mm.fees_from_text(about("baramati"), "2026-11-29", dt.date(2026, 11, 25))  # "Price : ₹1,399 (30% off)"
        self.assertEqual((min(fees), max(fees)), (499.0, 1399.0))

    def test_prize_money_is_not_a_fee(self):
        self.assertNotIn(1_000_000.0, mm.fees_from_text(about("baramati"), "2026-11-29", dt.date(2026, 11, 25)))
        self.assertNotIn(30_000.0, mm.fees_from_text(about("jbg_kolkata"), "2026-11-29", dt.date(2026, 11, 25)))

    def test_early_bird_counts_only_until_it_ends(self):
        text = about("jbg_kolkata")  # "₹1,500 + GST (Early Bird: ₹1,125 + GST till 22nd July 2026)"
        after = mm.fees_from_text(text, "2026-11-29", dt.date(2026, 11, 25))
        self.assertEqual((min(after), max(after)), (400.0, 1500.0))
        during = mm.fees_from_text(text, "2026-11-29", dt.date(2026, 7, 1))
        self.assertEqual((min(during), max(during)), (300.0, 1500.0))

    def test_plain_fee_lines(self):
        fees = mm.fees_from_text(about("mussoorie"), "2026-11-29", dt.date(2026, 11, 25))
        self.assertEqual((min(fees), max(fees)), (799.0, 4999.0))
        fees = mm.fees_from_text(about("brute_basar"), "2026-12-14", dt.date(2026, 11, 25))
        self.assertEqual((min(fees), max(fees)), (1500.0, 5500.0))

    def test_no_fee_lines_no_price(self):
        self.assertEqual(mm.fees_from_text(about("malad_walkathon"), "2026-11-28", dt.date(2026, 11, 25)), [])

    def test_written_forms(self):
        day = "2027-01-10"
        cases = {
            "Entry fee: Rs. 750 per runner": [750.0],
            "Registration fees: 700 Rs/Ticket Plus 18% GST": [700.0],
            "Fee - INR 1,200": [1200.0],
            "Early Bird Price: ₹999 till 31st December 2026. Price: ₹1,299": [1299.0, 999.0],
            "Early bird ₹800 (no end date given). Fee: ₹1,000": [1000.0],
            "Ticket Price Range : ₹1,500.00 – ₹5,500.00": [1500.0, 5500.0],
            "Kids run fee: ₹0. 10K fee: ₹900": [900.0],
            "Cash prize ₹50,000 for the winner": [],
        }
        for text, expected in cases.items():
            self.assertEqual(sorted(mm.fees_from_text(text, day, DEC_2)), sorted(expected), text)


class RegistrationWordsTests(unittest.TestCase):
    def test_sample_pages_say_nothing(self):
        for name in ("baramati", "jbg_kolkata", "mussoorie", "brute_basar", "malad_walkathon"):
            self.assertEqual(mm.registration_status_from_text(about(name), "2026-12-31", dt.date(2026, 11, 25)), "", name)

    def test_status_category_is_not_registration(self):
        text = "Status: Timed Category (RFID Chip). Register Now"
        self.assertEqual(mm.registration_status_from_text(text, "2027-01-10", DEC_2), "")

    def test_explicit_words(self):
        self.assertEqual(mm.registration_status_from_text("Registrations are closed.", "2027-01-10", DEC_2), "closed")
        self.assertEqual(mm.registration_status_from_text("Registrations are open!", "2027-01-10", DEC_2), "open")
        self.assertEqual(
            mm.registration_status_from_text("Last date of registration: 30th Nov 2026", "2027-01-10", DEC_2), "closed")

    def test_map_event_sends_fees_and_never_the_json_price(self):
        html = (SAMPLES / "event_baramati.html").read_text(encoding="utf-8")
        event_ld = mm.find_sports_event(html)
        event = mm.map_event(event_ld, event_ld["url"], mm.extract_about_text(html))
        self.assertEqual((event["price_min"], event["price_max"], event["price_currency"]), (499.0, 1399.0, "INR"))
        self.assertNotIn("registration_status", event)


if __name__ == "__main__":
    unittest.main()
