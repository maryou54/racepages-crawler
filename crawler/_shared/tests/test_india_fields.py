import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_fields import STATES, is_registration_page, state_after_city, state_from_text  # noqa: E402


class StateFromTextTests(unittest.TestCase):
    def test_a_state_named_as_part_of_the_location(self):
        self.assertEqual(state_from_text("Gandhi Maidan, Durgapur, West Bengal 713201, India"), "West Bengal")
        self.assertEqual(state_from_text("Pune, Maharashtra"), "Maharashtra")
        self.assertEqual(state_from_text("Shillong", "Meghalaya, India"), "Meghalaya")
        self.assertEqual(state_from_text("Changanassery,Kerala"), "Kerala")
        self.assertEqual(state_from_text("Chennai · Tamil Nadu"), "Tamil Nadu")
        self.assertEqual(state_from_text("Bengaluru, Karnataka - 560001"), "Karnataka")
        self.assertEqual(state_from_text("JAMMU & KASHMIR"), "Jammu and Kashmir")

    def test_spelling_and_older_names(self):
        self.assertEqual(state_from_text("Coimbatore, Tamilnadu"), "Tamil Nadu")
        self.assertEqual(state_from_text("Bhubaneswar, Orissa"), "Odisha")
        self.assertEqual(state_from_text("Raipur, Chattisgarh"), "Chhattisgarh")
        self.assertEqual(state_from_text("Pondicherry"), "Puducherry")
        self.assertEqual(state_from_text("Gulmarg, J & K"), "Jammu and Kashmir")
        self.assertEqual(state_from_text("Port Blair, Andaman & Nicobar"), "Andaman and Nicobar Islands")

    def test_cities_that_are_the_state_or_territory(self):
        for city, state in (("New Delhi", "Delhi"), ("Delhi", "Delhi"), ("Chandigarh", "Chandigarh"), ("Goa", "Goa"),
                            ("NEW DELHI 110001", "Delhi")):
            self.assertEqual(state_from_text(city), state)

    def test_a_state_inside_a_longer_name_does_not_count(self):
        self.assertEqual(state_from_text("Delhi Public School, Bengaluru"), "")
        self.assertEqual(state_from_text("Old Delhi Road, Gurugram"), "")
        self.assertEqual(state_from_text("Bank of Maharashtra, Shivajinagar"), "")
        self.assertEqual(state_from_text("Kerala House, New Delhi"), "Delhi")
        self.assertEqual(state_from_text("Chandigarh University, Mohali, Punjab"), "Punjab")
        self.assertEqual(state_from_text("Punjabi Bagh"), "")
        self.assertEqual(state_from_text("Goa Velha"), "")
        self.assertEqual(state_from_text("Mussoorie Uttarakhand"), "")  # no separator: not read
        self.assertEqual(state_from_text("Jammu"), "")

    def test_two_different_states_or_none_mean_empty(self):
        self.assertEqual(state_from_text("Mumbai, Maharashtra", "Goa"), "")
        self.assertEqual(state_from_text("Lonavala"), "")
        self.assertEqual(state_from_text("India"), "")
        self.assertEqual(state_from_text(""), "")
        self.assertEqual(state_from_text(None), "")

    def test_ncr_is_not_delhi(self):
        self.assertEqual(state_from_text("Delhi NCR"), "")
        self.assertEqual(state_from_text("Gurugram, Delhi NCR, Haryana"), "Haryana")
        self.assertEqual(state_from_text("Noida (NCR), Uttar Pradesh"), "Uttar Pradesh")

    def test_the_same_state_twice_is_still_one(self):
        self.assertEqual(state_from_text("Mumbai, Maharashtra", "MAHARASHTRA 400001"), "Maharashtra")
        self.assertEqual(len(STATES), 36)


class StateAfterCityTests(unittest.TestCase):
    def test_the_state_right_after_the_race_city(self):
        self.assertEqual(state_after_city("Venue: Taj Nature Walk, Agra, Uttar Pradesh 282001", "Agra"), "Uttar Pradesh")
        self.assertEqual(state_after_city("Race in Coimbatore - Tamilnadu.", "Coimbatore"), "Tamil Nadu")
        self.assertEqual(state_after_city("Thrissur (Kerala)", "Thrissur"), "Kerala")

    def test_anything_else_is_not_read(self):
        self.assertEqual(state_after_city("Gurugram, Delhi Public School", "Gurugram"), "")
        self.assertEqual(state_after_city("Gurugram, Delhi NCR", "Gurugram"), "")
        self.assertEqual(state_after_city("Our office: Bengaluru, Karnataka", "Coimbatore"), "")
        self.assertEqual(state_after_city("Basar, Andhra Pradesh. Basar, Arunachal Pradesh.", "Basar"), "")
        self.assertEqual(state_after_city("", "Agra"), "")


class RegistrationPageTests(unittest.TestCase):
    def test_pages_that_are_where_people_register(self):
        self.assertTrue(is_registration_page("https://www.aurovillemarathon.com/register"))
        self.assertTrue(is_registration_page("https://www.sportives.in/event/kids-cyclothon-60-40/register"))
        self.assertTrue(is_registration_page("https://velammalglobalschool.com/veerun/register.php"))
        self.assertTrue(is_registration_page("https://konfhub.com/kdm2027"))
        self.assertTrue(is_registration_page("https://www.citywoofer.com/e/lucknow-half-marathon-2026"))

    def test_other_pages(self):
        self.assertFalse(is_registration_page("https://www.kozhikodemarathon.in"))
        self.assertFalse(is_registration_page("https://konfhub.com/"))
        self.assertFalse(is_registration_page("https://www.asiaruncalendar.com/events/india/thrissur-marathon-2027"))
        self.assertFalse(is_registration_page("https://example.com/registered-users"))
        self.assertFalse(is_registration_page("ftp://konfhub.com/kdm2027"))
        self.assertFalse(is_registration_page(""))
        self.assertFalse(is_registration_page("http://[konfhub.com/register"))  # malformed: no error, no link


if __name__ == "__main__":
    unittest.main()
