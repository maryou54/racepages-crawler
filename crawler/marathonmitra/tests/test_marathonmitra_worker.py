"""Offline tests for marathonmitra_worker. No network access is used. Run: python -m unittest discover -s tests"""
import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent.parent / "_shared")]

import marathonmitra_worker as mm  # noqa: E402
from event_worker_common import Settings, parse_push_result  # noqa: E402

PAGE = (HERE.parent / "samples" / "event_page.synthetic.html").read_text(encoding="utf-8")
FROZEN = patch("event_worker_common.today", return_value="2026-11-25")  # latest-mode checks run as of this day


def setUpModule():
    FROZEN.start()


def tearDownModule():
    FROZEN.stop()
URL = "https://marathonmitra.com/events/example-city-half-marathon-2027"


def make_settings(**overrides) -> Settings:
    base = dict(source_key="marathonmitra", source_name="MarathonMitra", env_prefix="MARATHONMITRA",
                date_from="2000-01-01", date_to="2099-12-31", include_past=False,
                max_events_per_run=50, sleep_seconds=0)
    base.update(overrides)
    return Settings(**base)


def page_with(ld: dict) -> str:
    return f'<script type="application/ld+json">{json.dumps(ld)}</script>'


class FakeHttp:
    """Stands in for HttpClient: returns canned pages, records what was fetched."""
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.fetched: list[str] = []

    def get_text(self, url: str) -> str:
        self.fetched.append(url)
        if url not in self.pages:
            raise RuntimeError("HTTP 404")
        return self.pages[url]


class Patch:
    """Minimal attribute patcher, undone after each test."""
    def __init__(self):
        self._undo = []

    def setattr(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self):
        for obj, name, value in reversed(self._undo):
            setattr(obj, name, value)


def ld_for(name, date, city="Pune"):
    return {"@type": "SportsEvent", "name": name, "startDate": date,
            "location": {"address": {"addressCountry": "IN", "addressLocality": city}}}


def run_crawl(monkeypatch, pages, settings=None, robots=(True, 0.0, "robots checked"), sitemap_urls=None):
    monkeypatch.setattr(mm, "robots_allows", lambda *a: robots)
    urls = sitemap_urls if sitemap_urls is not None else list(pages)
    sitemap = "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"
    http = FakeHttp({mm.SITEMAP_URL: sitemap, **pages})
    logs: list[str] = []
    events = mm.crawl(settings or make_settings(), logs.append, http=http)
    return events, logs


class MarathonMitraTests(unittest.TestCase):
    def setUp(self):
        self.monkeypatch = Patch()
        self.addCleanup(self.monkeypatch.undo)

    # --- normal parsing -------------------------------------------------------

    def test_parses_synthetic_page_into_platform_event(self):
        event = mm.map_event(mm.find_sports_event(PAGE), URL, mm.extract_about_text(PAGE))
        assert event["source_id"] == "marathonmitra-example-city-half-marathon-2027"
        assert event["name_en"] == "Example City Half Marathon 2027"
        assert (event["country_code"], event["city"]) == ("IN", "Pune")
        assert (event["start_date"], event["end_date"]) == ("2027-01-17", "2027-01-17")
        assert event["event_type"] == "half_marathon"
        assert event["event_format"] == "in_person"
        assert event["distance"] == ["5 km", "10 km", "21.0975 km"]
        assert event["tags"] == ["5K", "10K", "21.1K"]
        assert "name_zh" not in event and "registration_status" not in event  # never send empty/unknown over real data
        assert event["official_url"] == "https://example-runners.test"
        assert event["source_url"] == URL
        assert event["status"] == "draft"
        assert event["raw_detail_status"] == "pending"


    def test_unreliable_price_is_never_sent(self):
        event = mm.map_event(mm.find_sports_event(PAGE), URL)
        assert "price_min" not in event and "price_max" not in event


    def test_about_text_strips_contact_details(self):
        text = mm.extract_about_text(PAGE)
        assert "flat, fast course" in text
        assert "₹1500" in text                      # kept for the platform's AI to read
        assert "@" not in text and "98765" not in text and "wa.me" not in text
        assert "Example Stadium" not in text        # stops at "Venue & Location"


    def test_sitemap_keeps_only_event_pages_and_dedupes(self):
        xml = """<urlset>
          <url><loc>https://marathonmitra.com/events</loc></url>
          <url><loc>https://marathonmitra.com/events/a-run-2026</loc></url>
          <url><loc>https://marathonmitra.com/events/a-run-2026/</loc></url>
          <url><loc>https://marathonmitra.com/virtual-events/v-run</loc></url>
          <url><loc>https://marathonmitra.com/stories/hello</loc></url>
          <url><loc>https://marathonmitra.com/events/b-run-2026</loc></url>
        </urlset>"""
        assert mm.parse_sitemap(xml) == [
            "https://marathonmitra.com/events/a-run-2026",
            "https://marathonmitra.com/events/b-run-2026",
        ]


    def test_event_type_classification(self):
        for name, kms, expected in [
        ("Ironman 70.3 Goa", [1.9, 90.0, 21.1], "triathlon"),
        ("Jaipur Ultra Run", [25.0, 50.0], "ultra"),
        ("Hill Trail Run", [12.0], "trail"),
        ("City Marathon", [5.0, 42.195], "marathon"),
        ("Winter Half Marathon", [2.0, 21.1], "half_marathon"),
        ("Run for Unity", [5.0], "other"),
        ("Tata Steel Marathon", [5.0, 10.0], "other"),  # named marathon, but no marathon distance
        ("Hills 25K Challenge", [10.0, 25.0], "other"),  # 25 km is not a half marathon
        ("Spring Marathon", [], "other"),  # no distance, no guess
    ]:
            with self.subTest(name=name, kms=kms, expected=expected):
                assert mm.classify_event_type(name, kms) == expected


    def test_distance_labels(self):
        for label, km in [
        ("Half Marathon", 21.0975), ("HM", 21.0975), ("21.1 km", 21.0975), ("Full Marathon", 42.195),
        ("42K", 42.195), ("10 Kms", 10.0), ("5K Fun Run", 5.0), ("Kids Run", None),
    ]:
            with self.subTest(label=label, km=km):
                assert mm.parse_km(label) == km


    def test_long_page_url_keeps_raw_detail_source_valid(self):
        long_url = "https://marathonmitra.com/events/" + "a" * 120
        event = mm.map_event(mm.find_sports_event(PAGE), long_url, "About the race.")
        assert event["raw_detail_source"] == "marathonmitra"


    # --- missing fields & empty pages ----------------------------------------

    def test_page_without_json_ld_returns_none(self):
        assert mm.find_sports_event("<html><body>Nothing here</body></html>") is None


    def test_broken_json_block_is_skipped_not_fatal(self):
        good = page_with({"@type": "SportsEvent", "name": "X", "startDate": "2027-02-01"})
        assert mm.find_sports_event('<script type="application/ld+json">{oops</script>' + good)["name"] == "X"


    def test_missing_start_date_is_rejected_not_guessed(self):
        assert mm.map_event({"@type": "SportsEvent", "name": "No Date Run"}, URL) is None


    def test_missing_optional_fields_are_omitted(self):
        event = mm.map_event({"name": "Bare Run 2027", "startDate": "2027-03-01"}, URL)
        assert "organizer_name" not in event and "raw_detail_text" not in event
        assert event["official_url"] == URL         # falls back to the evidence page


    # --- dates ----------------------------------------------------------------

    def test_utc_timestamp_converted_to_indian_race_day(self):
        assert mm.local_date("2026-10-31T18:30:00.000Z") == "2026-11-01"  # midnight IST
        assert mm.local_date("2026-11-01T00:00:00.000Z") == "2026-11-01"
        assert mm.local_date("not a date") == ""


    def test_reversed_dates_are_rejected_by_crawl(self):
        ld = {"@type": "SportsEvent", "name": "Backwards Run 2027", "startDate": "2027-05-10",
              "endDate": "2027-05-01", "location": {"address": {"addressCountry": "IN", "addressLocality": "Goa"}}}
        events, _ = run_crawl(self.monkeypatch, {"https://marathonmitra.com/events/backwards-run-2027": page_with(ld)})
        assert events == []


    # --- stable source_id ----------------------------------------------------

    def test_source_id_is_stable_across_runs(self):
        first = mm.map_event(mm.find_sports_event(PAGE), URL)["source_id"]
        second = mm.map_event(mm.find_sports_event(PAGE), URL + "/")["source_id"]
        assert first == second


    def test_slug_without_year_gets_race_year(self):
        assert mm.make_source_id("ironman-703-goa", "2026-10-25") == "marathonmitra-ironman-703-goa-2026"
        assert mm.make_source_id("ironman-703-goa", "2027-10-24") == "marathonmitra-ironman-703-goa-2027"
        assert mm.make_source_id("pune-run-2026", "2026-11-01") == "marathonmitra-pune-run-2026"


    # --- crawl loop: latest/backfill, dedupe, robots ---------------------------

    def test_latest_excludes_past_and_backfill_includes_it(self):
        pages = {
            "https://marathonmitra.com/events/old-run-2020": page_with(ld_for("Old Run 2020", "2020-02-02")),
            "https://marathonmitra.com/events/new-run-2099": page_with(ld_for("New Run 2099", "2099-02-02")),
        }
        latest, _ = run_crawl(self.monkeypatch, pages, make_settings(date_from="2026-10-30", date_to="2100-01-01"))
        assert [e["name_en"] for e in latest] == ["New Run 2099"]

        backfill, _ = run_crawl(self.monkeypatch, pages, make_settings(include_past=True, date_from="2000-01-01", date_to="2026-10-29"))
        assert [e["name_en"] for e in backfill] == ["Old Run 2020"]


    def test_duplicate_pages_produce_one_event(self):
        page = page_with(ld_for("Twin Run", "2099-03-03"))
        pages = {
            "https://marathonmitra.com/events/twin-run": page,
            "https://marathonmitra.com/events/twin-run/": page,
        }
        events, _ = run_crawl(self.monkeypatch, pages)
        assert len(events) == 1


    def test_robots_disallow_stops_before_fetching_events(self):
        with self.assertRaisesRegex(RuntimeError, "BLOCKED_ROBOTS"):
            run_crawl(self.monkeypatch, {}, robots=(False, 0.0, "robots unavailable: timeout"))


    def test_failed_page_is_skipped_and_crawl_continues(self):
        good = "https://marathonmitra.com/events/good-run-2099"
        events, logs = run_crawl(
            self.monkeypatch,
            {good: page_with(ld_for("Good Run 2099", "2099-04-04"))},
            sitemap_urls=["https://marathonmitra.com/events/gone-2099", good],
        )
        assert [e["name_en"] for e in events] == ["Good Run 2099"]
        assert any("fetch failed" in line for line in logs)


    # --- minor HTML structure changes ----------------------------------------

    def test_survives_graph_wrapper_and_type_list(self):
        html = page_with({"@context": "https://schema.org", "@graph": [
            {"@type": "WebPage"},
            {"@type": ["SportsEvent", "Event"], "name": "Graph Run", "startDate": "2027-06-06"},
        ]})
        assert mm.find_sports_event(html)["name"] == "Graph Run"


    def test_survives_extra_attributes_on_script_tag(self):
        html = ('<script id="ld-1" type="application/ld+json" nonce="abc">'
                + json.dumps({"@type": "SportsEvent", "name": "Attr Run", "startDate": "2027-07-07"}) + "</script>")
        assert mm.find_sports_event(html)["name"] == "Attr Run"


    # --- dry run & push statistics -------------------------------------------

    def test_dry_run_never_contacts_platform(self):
        import event_worker_common as common

        def explode(*args, **kwargs):
            raise AssertionError("dry run must not create a PlatformClient")

        self.monkeypatch.setattr(common, "PlatformClient", explode)
        fake_event = mm.map_event(mm.find_sports_event(PAGE), URL)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert common.run_dry(make_settings(), lambda s, log: [fake_event], limit=1) == 0
        assert "parsed_count=1" in out.getvalue()


    def test_partial_push_success_is_counted_correctly(self):
        body = {"data": {"items": [
            {"operation": "created"}, {"operation": "updated"}, {"operation": "restored"},
        ], "failed_count": 2, "errors": ["bad date", "missing city"]}}
        imported, updated, auto, failed, errors = parse_push_result(body, batch_size=5)
        assert (imported, updated, auto, failed) == (2, 1, 0, 2)
        assert "bad date" in errors


    def test_unreachable_robots_raises_robots_unreachable(self):
        settings = mm.Settings("marathonmitra", "MarathonMitra", "MARATHONMITRA")

        def unreachable(s, *a):
            s.robots_unreachable = True
            return (False, 0.0, "robots unavailable: certificate has expired")

        self.monkeypatch.setattr(mm, "robots_allows", unreachable)
        with self.assertRaisesRegex(mm.RobotsUnreachable, "could not be read"):
            mm.crawl(settings, lambda m: None)


    def test_explicit_disallow_is_not_a_deferral(self):
        with self.assertRaises(RuntimeError) as info:
            run_crawl(self.monkeypatch, {}, robots=(False, 0.0, "robots checked"))
        if mm.RobotsUnreachable is not RuntimeError:
            assert not isinstance(info.exception, mm.RobotsUnreachable)


    def test_access_denied_on_an_event_page_stops_the_run(self):
        for status in ["429", "503"]:
            with self.subTest(status=status):
                class Denied(FakeHttp):
                    def get_text(self, url):
                        if url not in (mm.SITEMAP_URL, mm.ROBOTS_URL):
                            self.fetched.append(url)
                            raise RuntimeError(f"HTTP {status}: no")
                        return super().get_text(url)

                self.monkeypatch.setattr(mm, "robots_allows", lambda *a: (True, 0.0, "robots checked"))
                self.monkeypatch.setattr(mm, "discover_listing", lambda *a, **k: [])  # event pages are tested here
                pages = ["https://marathonmitra.com/events/a-run-2027", "https://marathonmitra.com/events/b-run-2027"]
                http = Denied({mm.SITEMAP_URL: "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in pages) + "</urlset>"})
                with self.assertRaisesRegex(RuntimeError, "SOURCE_ACCESS_DENIED_OR_UNAVAILABLE"):
                    mm.crawl(make_settings(), print, http=http)
                assert http.fetched == [mm.ROBOTS_URL, mm.SITEMAP_URL, pages[0]]  # stopped at the first refusal


    def test_missing_event_page_is_still_skipped(self):
        good = "https://marathonmitra.com/events/good-run-2027"
        self.monkeypatch.setattr(mm, "robots_allows", lambda *a: (True, 0.0, "robots checked"))
        events, logs = run_crawl(self.monkeypatch, {}, sitemap_urls=["https://marathonmitra.com/events/gone-2027"])
        assert events == [] and any("fetch failed" in l for l in logs)


    def test_403_on_one_page_is_skipped_and_the_run_continues(self):
        for status in ["401", "403"]:
            with self.subTest(status=status):
                blocked, good = "https://marathonmitra.com/events/blocked-run-2027", "https://marathonmitra.com/events/good-run-2027"

                class Mixed(FakeHttp):
                    def get_text(self, url):
                        if url == blocked:
                            self.fetched.append(url)
                            raise RuntimeError(f"HTTP {status}: no")
                        return super().get_text(url)

                self.monkeypatch.setattr(mm, "robots_allows", lambda *a: (True, 0.0, "robots checked"))
                sitemap = "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in (blocked, good)) + "</urlset>"
                http = Mixed({mm.SITEMAP_URL: sitemap, good: page_with(ld_for("Good Run 2027", "2027-05-05"))})
                events = mm.crawl(make_settings(), lambda m: None, http=http)
                assert [e["source_url"] for e in events] == [good]
                assert blocked in http.fetched


SAMPLES = HERE.parent / "samples"


def real_page(name: str) -> dict:
    """A real MarathonMitra page saved in November 2026 (contact details redacted), mapped as the crawler would."""
    html = (SAMPLES / f"event_{name}.html").read_text(encoding="utf-8")
    url = mm.find_sports_event(html)["url"]
    return mm.map_event(mm.find_sports_event(html), url, mm.extract_about_text(html))


class RealPageTests(unittest.TestCase):
    """Dates, cities, distances and types checked against each race's own website (Nov 2026)."""

    def test_full_marathon(self):
        event = real_page("baramati")  # site writes 21km / 42km
        self.assertEqual((event["name_en"], event["city"], event["start_date"]), ("Baramati Power Marathon 2026", "Baramati", "2026-11-29"))
        self.assertEqual(event["distance"], ["5 km", "10 km", "21.0975 km", "42.195 km"])
        self.assertEqual((event["event_type"], event["tags"]), ("marathon", ["5K", "10K", "21.1K", "42.2K"]))
        self.assertEqual(event["official_url"], "https://www.bpmorg.com/")
        self.assertEqual((event["price_min"], event["price_max"]), (499.0, 1399.0))  # the fee lines; the JSON says "0"

    def test_city_marathon(self):
        event = real_page("jbg_kolkata")
        self.assertEqual((event["city"], event["start_date"], event["event_type"]), ("Kolkata", "2026-11-29", "marathon"))
        self.assertEqual(event["source_id"], "marathonmitra-jbg-kolkata-marathon-2026")

    def test_ultras(self):
        brute = real_page("brute_basar")  # Friday 27 Nov 2026, as on brutebasar.in
        self.assertEqual((brute["city"], brute["start_date"], brute["event_type"]), ("Basar", "2026-11-27", "ultra"))
        self.assertEqual(brute["distance"], ["5 km", "10 km", "30 km", "50 km"])
        self.assertEqual(brute["source_id"], "marathonmitra-brute-basar-60-ultra-trail-2026")  # no year in the slug
        mussoorie = real_page("mussoorie")
        self.assertEqual((mussoorie["city"], mussoorie["event_type"], mussoorie["distance"][-1]), ("Mussoorie", "ultra", "50 km"))

    def test_walkathon_is_kept_as_other(self):
        event = real_page("malad_walkathon")
        self.assertEqual((event["name_en"], event["city"], event["start_date"]), ("Nirmal Bang Malad Walkathon 7.0", "Mumbai", "2026-11-29"))
        self.assertEqual((event["event_type"], event["distance"]), ("other", ["3 km", "5 km", "10 km"]))

    def test_contact_details_never_reach_the_platform(self):
        for name in ("baramati", "jbg_kolkata", "brute_basar", "mussoorie", "malad_walkathon"):
            with self.subTest(name=name):
                text = json.dumps(real_page(name), ensure_ascii=False)
                self.assertNotRegex(text, r"[\w.+-]+@[\w-]+\.[\w.]+|(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}")


class UpcomingListTests(unittest.TestCase):
    """The sitemap lists only some event pages, so the crawler also reads the upcoming-events list."""

    def setUp(self):
        self.monkeypatch = Patch()
        self.addCleanup(self.monkeypatch.undo)
        self.monkeypatch.setattr(mm, "robots_allows", lambda *a: (True, 0.0, "robots checked"))
        self.monkeypatch.setattr(mm.time, "sleep", lambda s: None)

    def test_upcoming_list_without_a_page_count_ends_at_a_page_that_adds_nothing(self):
        pages = {
            1: '<a href="/events/a-run-2027">a</a><a href="/events/b-run-2027">b</a>',
            2: '<a href="/events/c-run-2027">c</a><a href="/events">all</a>',
            3: '<a href="/events/c-run-2027">c again</a>',
            4: '<a href="/events/d-run-2027">d</a>',
        }
        http = ListHttp(lambda n: pages[n])
        settings = make_settings()
        settings.max_pages = 50
        found = mm.discover_listing(http, settings, 0.0, lambda line: None)
        self.assertEqual(found, [EVENTS + "a-run-2027", EVENTS + "b-run-2027", EVENTS + "c-run-2027"])
        self.assertEqual(len(http.fetched), 3)

    def test_every_counted_page_is_read_even_after_a_page_that_adds_nothing(self):
        # The old rule stopped at the first page that added nothing new (the Dec 14, 2026 run read 14 list pages and
        # missed 23 upcoming races still listed). With "Page 1 of 4" shown, pages 3 and 4 are still read.
        pages = {
            1: '<a href="/events/a-run-2027">a</a> Page <!-- -->1<!-- --> of <!-- -->4',
            2: '<a href="/events/b-run-2027">b</a>',
            3: '<a href="/events/b-run-2027">b again</a>',
            4: '<a href="/events/c-run-2027">c</a>',
        }
        http = ListHttp(lambda n: pages[n])
        settings = make_settings()
        settings.max_pages = 50
        found = mm.discover_listing(http, settings, 0.0, lambda line: None)
        self.assertEqual(found, [EVENTS + "a-run-2027", EVENTS + "b-run-2027", EVENTS + "c-run-2027"])

    def test_a_list_that_moved_while_read_is_read_once_more(self):
        # first read: a race added at the top pushes "b" from page 1 to page 2, so "c" is pushed off the last page
        first = {1: ["new", "a"], 2: ["a", "b"]}
        second = {1: ["new", "a"], 2: ["b", "c"]}
        reads = []

        def page_for(n):
            reads.append(n)
            links = (first if len(reads) <= 2 else second)[n]
            return "".join(f'<a href="/events/{x}-run-2027">x</a>' for x in links) + f" Page {n} of 2"

        http = ListHttp(page_for)
        settings = make_settings()
        settings.max_pages = 50
        logs = []
        found = mm.discover_listing(http, settings, 0.0, logs.append)
        self.assertEqual(found, [EVENTS + x + "-run-2027" for x in ("new", "a", "b", "c")])
        self.assertEqual(len(http.fetched), 4)  # read twice, never a third time
        self.assertTrue(any("reading it again" in line for line in logs))

    def test_a_list_that_did_not_move_is_read_once(self):
        http = ListHttp(lambda n: f'<a href="/events/run-{n}-2027">x</a> Page {n} of 3')
        settings = make_settings()
        settings.max_pages = 50
        self.assertEqual(len(mm.discover_listing(http, settings, 0.0, lambda line: None)), 3)
        self.assertEqual(len(http.fetched), 3)

    def test_an_empty_list_page_ends_the_list(self):
        http = ListHttp(lambda n: (f'<a href="/events/run-{n}-2027">x</a>' if n == 1 else "") + f" Page {n} of 9")
        settings = make_settings()
        settings.max_pages = 50
        self.assertEqual(len(mm.discover_listing(http, settings, 0.0, lambda line: None)), 1)
        self.assertEqual(len(http.fetched), 2)

    def test_upcoming_list_respects_max_pages(self):
        http = ListHttp(lambda n: f'<a href="/events/run-{n}-2027">x</a> Page {n} of 16')
        settings = make_settings()
        settings.max_pages = 1  # a default worker run reads only the first list page
        self.assertEqual(len(mm.discover_listing(http, settings, 0.0, lambda line: None)), 1)
        self.assertEqual(len(http.fetched), 1)


EVENTS = "https://marathonmitra.com/events/"


class ListHttp:
    """Serves upcoming-list pages by page number and records what was fetched."""

    def __init__(self, page_for):
        self.page_for = page_for
        self.fetched = []

    def get_text(self, url):
        self.fetched.append(url)
        return self.page_for(int(url.rsplit("=", 1)[1]))


if __name__ == "__main__":
    unittest.main()

class OrganizerDateFixTests(unittest.TestCase):
    def make(self, name, start, end):
        return {"name_en": name, "start_date": start, "end_date": end, "tags": [], "raw_detail_text": "About."}

    def test_known_wrong_date_is_corrected_to_the_organizers(self):
        name, (wrong, start, end, site) = next(iter(mm.ORGANIZER_DATES.items()))
        e = self.make(name.title(), wrong, wrong)
        note = mm.organizer_date_fix(e)
        self.assertEqual((e["start_date"], e["end_date"]), (start, end))
        self.assertIn("date-corrected-organizer", e["tags"])
        self.assertIn(site, note)
        self.assertIn(site, e["raw_detail_text"])

    def test_no_change_once_the_source_has_another_date(self):
        name = next(iter(mm.ORGANIZER_DATES))
        e = self.make(name, "2030-01-01", "2030-01-01")
        self.assertEqual(mm.organizer_date_fix(e), "")
        self.assertEqual(e["start_date"], "2030-01-01")

    def test_unknown_races_are_untouched(self):
        e = self.make("Some Other Run", "2027-01-01", "2027-01-01")
        self.assertEqual(mm.organizer_date_fix(e), "")
        self.assertEqual(e["tags"], [])



class OutsideIndiaTests(unittest.TestCase):
    def test_foreign_city_in_name_or_city_is_caught(self):
        self.assertTrue(mm.OUTSIDE_INDIA.search("TCS Sydney Marathon presented by ASICS 2027 Sydney"))
        self.assertFalse(mm.OUTSIDE_INDIA.search("Jawai Trail Run Bali"))
        self.assertFalse(mm.OUTSIDE_INDIA.search("Pune Half Marathon Pune"))

    def test_new_organizer_dates(self):
        e = {"name_en": "HEALTHON HALF MARATHON 2026 – PRAYAGRAJ", "start_date": "2026-12-06",
             "end_date": "2026-12-06", "tags": []}
        self.assertTrue(mm.organizer_date_fix(e))
        self.assertEqual(e["start_date"], "2027-01-10")


class CityFromAddressTests(unittest.TestCase):
    def test_city_taken_from_venue_address(self):
        self.assertEqual(mm.city_from_address("Gandhi Maidan, Durgapur, West Bengal 713201, India"), "Durgapur")
        self.assertEqual(mm.city_from_address("", "BHS School Ground, Prayagraj, Uttar Pradesh"), "Prayagraj")

    def test_near_and_district_are_trimmed(self):
        self.assertEqual(mm.city_from_address("Bus Stand, near Ateli"), "Ateli")
        self.assertEqual(mm.city_from_address("Netarhat, Latehar district, Jharkhand"), "Latehar")

    def test_nothing_clean_means_no_city(self):
        self.assertEqual(mm.city_from_address("Maharashtra, India"), "")
        self.assertEqual(mm.city_from_address("Near the old bus stand"), "")
        self.assertEqual(mm.city_from_address(""), "")

    def test_map_event_uses_it_and_tags_it(self):
        ld = {"name": "Test Run", "startDate": "2099-01-10",
              "location": {"name": "Gandhi Maidan", "address": {"streetAddress": "Gandhi Maidan, Durgapur, West Bengal",
                                                                 "addressCountry": "IN"}}}
        e = mm.map_event(ld, "https://marathonmitra.com/events/test-run")
        self.assertEqual(e["city"], "Durgapur")
        self.assertIn("city-from-venue-address", e["tags"])
