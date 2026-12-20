"""Offline tests: every network path is mocked, so these never touch the source or the platform.

Run from crawler/marathontracks:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import marathontracks_worker as w  # noqa: E402  (also puts ../_shared on sys.path)
import event_worker_common as common  # noqa: E402

SAMPLES = ROOT / "samples"
HARBOUR = f"{w.BASE}/details.php?slug=harbour-half-2099"
PAGES = {
    w.LISTING_URL: "listing_page1.html",
    f"{w.LISTING_URL}?page=2": "listing_page2.html",
    HARBOUR: "detail_harbour-half-2099.html",
    f"{w.BASE}/details.php?slug=city-night-run-2099": "detail_city-night-run-2099.html",
    f"{w.BASE}/details.php?slug=hill-trail-ultra-2099": "detail_hill-trail-ultra-2099.html",
    f"{w.BASE}/details.php?slug=old-classic-2020": "detail_old-classic-2020.html",
}
ROBOTS_OK = (True, 0.0, "robots checked")


def sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


def make_fetch(overrides: dict[str, str] | None = None, calls: list[str] | None = None):
    """Fake fetch_page: serves fixture files, with optional raw-HTML overrides keyed by URL."""
    overrides = overrides or {}

    def fake(http, url):
        if calls is not None:
            calls.append(url)
        if url in overrides:
            return overrides[url]
        return sample(PAGES[url]) if url in PAGES else None

    return fake


def make_settings(**kw) -> common.Settings:
    base = dict(
        source_key=w.SOURCE_KEY, source_name=w.SOURCE_NAME, env_prefix=w.ENV_PREFIX,
        sleep_seconds=0.0, max_events_per_run=10, max_pages=3, start_page=1,
        mode="latest", include_past=False, date_from=common.today(), date_to="2100-12-31",
    )
    base.update(kw)
    return common.Settings(**base)


def run_crawl(settings=None, fetch=None):
    logs: list[str] = []
    with mock.patch.object(w, "robots_allows", return_value=ROBOTS_OK), \
            mock.patch.object(w, "fetch_page", fetch or make_fetch()), \
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("real network call")):
        events = w.crawl(settings or make_settings(), logs.append)
    return events, logs


def parse_fixture(name: str):
    return w.parse_detail(sample(name))


class ListingTests(unittest.TestCase):
    def test_parses_candidates_and_next_link(self):
        cards, has_next = w.parse_listing(sample("listing_page1.html"))
        self.assertEqual([c.slug for c in cards], ["harbour-half-2099", "city-night-run-2099", "old-classic-2020"])
        self.assertTrue(has_next)
        self.assertEqual(cards[0].url, HARBOUR)

    def test_empty_and_garbage_pages(self):
        self.assertEqual(w.parse_listing(""), ([], False))
        self.assertEqual(w.parse_listing("<html><body><p>No races</p></body></html>"), ([], False))

    def test_duplicate_cards_and_pages_are_fetched_once(self):
        calls: list[str] = []
        events, _ = run_crawl(fetch=make_fetch(calls=calls))
        details = [u for u in calls if "details.php" in u]
        self.assertEqual(len(details), len(set(details)))
        self.assertEqual(len({e["source_id"] for e in events}), len(events))

    def test_stops_when_a_page_adds_nothing_new(self):
        calls: list[str] = []
        same = {f"{w.LISTING_URL}?page=2": sample("listing_page1.html")}
        run_crawl(fetch=make_fetch(same, calls))
        self.assertEqual([u for u in calls if "details.php" not in u and not u.endswith("/robots.txt")],
                         [w.LISTING_URL, f"{w.LISTING_URL}?page=2"])

    def test_empty_listing_returns_no_events(self):
        events, logs = run_crawl(fetch=make_fetch({w.LISTING_URL: "<html></html>"}))
        self.assertEqual(events, [])
        self.assertTrue(any("parsed 0 candidate" in l for l in logs))


class DetailMappingTests(unittest.TestCase):
    def event(self, slug: str, name: str):
        cand = w.Candidate(slug, f"{w.BASE}/details.php?slug={slug}")
        event, reason = w.to_event(parse_fixture(name), cand, make_settings())
        self.assertEqual(reason, "")
        return event

    def test_external_race_full_mapping(self):
        e = self.event("harbour-half-2099", "detail_harbour-half-2099.html")
        self.assertEqual(e["source_id"], "marathontracks-harbour-half-2099")
        self.assertEqual(e["source_url"], HARBOUR)
        self.assertEqual(e["name_en"], "Example Harbour Half 2099")
        self.assertEqual((e["country_code"], e["city"]), ("IN", "Mumbai"))
        self.assertEqual((e["start_date"], e["end_date"]), ("2099-11-14", "2099-11-14"))
        self.assertEqual(e["event_type"], "marathon")
        self.assertEqual(e["distance"], ["5 km", "10 km", "21.0975 km", "42.195 km"])
        self.assertEqual(e["official_url"], "https://harbourhalf.example.org/")  # utm params stripped
        self.assertEqual(e["registration_status"], "open")
        self.assertEqual((e["price_min"], e["price_currency"]), (799, "INR"))
        self.assertEqual(e["course_type"], "road")
        self.assertEqual(e["organizer_name"], "Harbour Events Pvt Ltd")
        self.assertEqual(e["status"], "draft")
        self.assertIn("Maharashtra", e["tags"])
        self.assertIn("road", e["tags"])

    def test_facts_only_nothing_extra_is_sent(self):
        e = self.event("harbour-half-2099", "detail_harbour-half-2099.html")
        banned = {"desc_en", "desc_zh", "raw_detail_text", "raw_detail_source", "image_url", "gallery_images",
                  "latitude", "longitude", "official_certified", "altitude_m", "price_max"}
        self.assertFalse(banned & set(e))

    def test_on_site_ticketing_race_falls_back_to_source_page_and_drops_emails(self):
        e = self.event("city-night-run-2099", "detail_city-night-run-2099.html")
        self.assertEqual(e["official_url"], e["source_url"])
        self.assertEqual(e["registration_status"], "open")  # 'Closing soon'
        self.assertEqual(e["organizer_name"], "NIGHT RUN CLUB")
        self.assertNotIn("@", json.dumps(e))
        self.assertNotIn("+91", json.dumps(e))
        self.assertEqual(e["event_type"], "other")

    def test_trail_ultra(self):
        e = self.event("hill-trail-ultra-2099", "detail_hill-trail-ultra-2099.html")
        self.assertEqual(e["event_type"], "ultra")
        self.assertEqual(e["course_type"], "trail")
        self.assertEqual((e["start_date"], e["end_date"]), ("2100-01-10", "2100-01-11"))
        self.assertEqual(e["official_url"], "https://hilltrail.example/ultra")  # organizer website
        self.assertEqual(e["certification_type"], "Course measured by organizer")
        self.assertNotIn("official_certified", e)
        self.assertEqual(e["registration_status"], "open")  # 'Early bird'
        self.assertNotIn("3200", json.dumps(e))  # elevation gain has no platform field

    def test_unknown_terrain_and_badge_are_omitted_not_guessed(self):
        html = sample("detail_harbour-half-2099.html").replace("● Reg. open", "● Sold out soon").replace(
            "<div>Road</div>", "<div>Gravel</div>")
        cand = w.Candidate("harbour-half-2099", HARBOUR)
        e, _ = w.to_event(w.parse_detail(html), cand, make_settings())
        self.assertNotIn("registration_status", e)
        self.assertNotIn("course_type", e)

    def test_distance_normalisation_and_event_types(self):
        self.assertEqual(w.normalize_distances(["Full", "Half", "10K", "5K", "Kids Run", "10K"]),
                         ["42.195 km", "21.0975 km", "10 km", "5 km", "Kids Run"])
        self.assertEqual(w.normalize_distances(["26.2 mi"]), ["42.1648 km"])
        c = w.classify_event_type
        self.assertEqual(c("X Half Marathon", ["Half"], "Road"), "half_marathon")
        self.assertEqual(c("X", ["10K", "5K"], "Road"), "other")
        self.assertEqual(c("Kolkata 25K", ["25K"], "Road"), "other")  # a 25K is not a half marathon
        self.assertEqual(c("X", ["Full"], "Road"), "marathon")
        self.assertEqual(c("X", ["45K"], "Road"), "ultra")
        self.assertEqual(c("X", ["25K", "10K"], "Trail"), "trail")
        self.assertEqual(c("X", ["100K", "50K"], "Trail"), "ultra")
        self.assertEqual(c("X Triathlon", ["Sprint"], ""), "triathlon")
        self.assertEqual(c("X Cyclothon", ["50K"], ""), "cycling")

    def test_virtual_is_only_set_when_stated(self):
        html = sample("detail_city-night-run-2099.html").replace("Example City Night Run 2099", "Virtual Night Run 2099")
        e, _ = w.to_event(w.parse_detail(html), w.Candidate("v", f"{w.BASE}/details.php?slug=v"), make_settings())
        self.assertEqual(e["event_format"], "virtual")
        e2 = self.event("city-night-run-2099", "detail_city-night-run-2099.html")
        self.assertEqual(e2["event_format"], "in_person")


class EnduranceFilteringTests(unittest.TestCase):
    def test_known_real_site_art_competition_is_rejected(self):
        p = parse_fixture("detail_city-night-run-2099.html")
        p["name"] = "VEDANTA CHITHIRAM ART & COLORING & DRAWING CHAMPIONS 2026"
        p["terrain"] = "Road"  # site incorrectly gives sports metadata to this listing
        p["chips"] = []
        event, reason = w.to_event(p, w.Candidate("art", f"{w.BASE}/details.php?slug=art"), make_settings())
        self.assertIsNone(event)
        self.assertEqual(reason, "non-endurance event")

    def test_kolkata_25k_and_walkathon_are_kept(self):
        p = parse_fixture("detail_city-night-run-2099.html")
        for name in ("Kolkata 25K 2026", "CHENNAI RISEUP VEDANTA KID’S WALKATHON (1KM – 3LAPS WALK) 2026"):
            p["name"] = name
            p["chips"] = []
            event, reason = w.to_event(p, w.Candidate("sport", f"{w.BASE}/details.php?slug=sport"), make_settings())
            self.assertEqual(reason, "", name)
            self.assertIsNotNone(event)

    def test_road_badge_or_unrelated_competition_is_not_sufficient(self):
        p = parse_fixture("detail_city-night-run-2099.html")
        p["terrain"] = "Road"
        p["chips"] = []
        for name in ("National Chess Championship 2026", "Bangalore Yoga Festival", "Community Cultural Day"):
            p["name"] = name
            event, reason = w.to_event(p, w.Candidate("n", f"{w.BASE}/details.php?slug=n"), make_settings())
            self.assertIsNone(event, name)
            self.assertEqual(reason, "non-endurance event")

    def test_distance_chips_allow_a_name_without_race_keywords(self):
        p = parse_fixture("detail_city-night-run-2099.html")
        p["name"] = "Example City Fitness Event 2099"
        p["chips"] = ["5K", "10K"]
        event, reason = w.to_event(p, w.Candidate("dist", f"{w.BASE}/details.php?slug=dist"), make_settings())
        self.assertEqual(reason, "")
        self.assertIsNotNone(event)

    def test_non_sport_name_wins_even_if_distance_chips_exist(self):
        p = parse_fixture("detail_city-night-run-2099.html")
        p["name"] = "Children's Painting Competition 2026"
        p["chips"] = ["5K"]
        event, reason = w.to_event(p, w.Candidate("paint", f"{w.BASE}/details.php?slug=paint"), make_settings())
        self.assertIsNone(event)
        self.assertEqual(reason, "non-endurance event")


class MissingAndInvalidDataTests(unittest.TestCase):
    def reason_for(self, mutate) -> str:
        html = mutate(sample("detail_harbour-half-2099.html"))
        e, reason = w.to_event(w.parse_detail(html), w.Candidate("harbour-half-2099", HARBOUR), make_settings())
        self.assertIsNone(e)
        return reason

    def test_missing_name(self):
        self.assertIn("missing name_en", self.reason_for(lambda h: re.sub(r"<h1>.*?</h1>", "", h)))

    def test_missing_city(self):
        self.assertIn("missing city", self.reason_for(lambda h: h.replace("<div>Mumbai</div>", "")))

    def test_missing_country_is_not_guessed(self):
        self.assertIn("missing country_code", self.reason_for(lambda h: h.replace("Maharashtra, India", "Maharashtra")))

    def test_missing_distances_do_not_borrow_the_next_line(self):
        html = sample("detail_harbour-half-2099.html").replace(
            "<div>Distances</div><div>5K · 10K · Half · Full</div>", "<div>Distances</div>")
        e, _ = w.to_event(w.parse_detail(html), w.Candidate("harbour-half-2099", HARBOUR), make_settings())
        self.assertNotIn("distance", e)
        self.assertNotIn("categories", json.dumps(e))

    def test_missing_state_line_is_not_taken_for_the_city(self):
        p = w.parse_detail(sample("detail_harbour-half-2099.html").replace("<div>Maharashtra, India</div>", ""))
        self.assertEqual((p["city"], p["country"]), ("Mumbai", ""))

    def test_missing_date(self):
        self.assertIn("start_date", self.reason_for(lambda h: h.replace("14 Nov 2099", "")))

    def test_impossible_date(self):
        self.assertIn("start_date", self.reason_for(lambda h: h.replace("14 Nov 2099", "31 Feb 2099")))

    def test_reversed_dates(self):
        self.assertEqual(self.reason_for(lambda h: h.replace("14 Nov 2099", "20 Nov 2099 to 14 Nov 2099")), "reversed dates")

    def test_parse_dates_formats(self):
        d = dt.date
        self.assertEqual(w.parse_dates("31 Oct 2026"), (d(2026, 10, 31), d(2026, 10, 31)))
        self.assertEqual(w.parse_dates("30 to 31 Oct 2026"), (d(2026, 10, 30), d(2026, 10, 31)))
        self.assertEqual(w.parse_dates("30 Oct to 2 Nov 2026"), (d(2026, 10, 30), d(2026, 11, 2)))
        self.assertEqual(w.parse_dates("30 Dec 2026 to 2 Jan 2027"), (d(2026, 12, 30), d(2027, 1, 2)))
        self.assertEqual(w.parse_dates("soon"), (None, None))

    def test_empty_detail_page_is_skipped_not_fatal(self):
        events, logs = run_crawl(fetch=make_fetch({HARBOUR: ""}))
        self.assertNotIn("marathontracks-harbour-half-2099", [e["source_id"] for e in events])
        self.assertTrue(any("Skipped harbour-half-2099" in l for l in logs))

    def test_missing_page_is_skipped(self):
        events, logs = run_crawl(fetch=make_fetch({HARBOUR: None}))
        self.assertTrue(any("page not found" in l or "missing" in l for l in logs))


class SourceIdTests(unittest.TestCase):
    def test_stable_across_runs_and_page_changes(self):
        first, _ = run_crawl()
        renamed = sample("detail_harbour-half-2099.html").replace("Example Harbour Half 2099", "Renamed Race")
        second, _ = run_crawl(fetch=make_fetch({HARBOUR: renamed}))
        self.assertEqual({e["source_id"] for e in first}, {e["source_id"] for e in second})
        self.assertEqual(len(first), 3)

    def test_different_editions_get_different_ids(self):
        self.assertNotEqual(common.stable_id(w.SOURCE_KEY, "harbour-half-2099"), common.stable_id(w.SOURCE_KEY, "harbour-half-2100"))

    def test_id_fits_platform_limit(self):
        self.assertLessEqual(len(common.stable_id(w.SOURCE_KEY, "x" * 400)), 100)


class LatestBackfillTests(unittest.TestCase):
    def test_latest_excludes_past_events(self):
        events, logs = run_crawl(make_settings(mode="latest"))
        ids = {e["source_id"] for e in events}
        self.assertNotIn("marathontracks-old-classic-2020", ids)
        self.assertEqual(len(ids), 3)
        self.assertTrue(any("past event" in l for l in logs))

    def test_backfill_returns_only_past_events(self):
        yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        events, _ = run_crawl(make_settings(mode="backfill", include_past=True, date_from="2000-01-01", date_to=yesterday))
        self.assertEqual([e["source_id"] for e in events], ["marathontracks-old-classic-2020"])

    def test_date_window_applies(self):
        events, _ = run_crawl(make_settings(date_to="2099-12-31"))
        self.assertNotIn("marathontracks-hill-trail-ultra-2099", [e["source_id"] for e in events])  # starts 2100


class RobotsAndBlockingTests(unittest.TestCase):
    def test_event_page_robots_disallows_is_never_read(self):
        everything, _ = run_crawl()
        blocked = sorted(u for u in PAGES if "details.php" in u)[0]
        path = blocked.split("marathontracks.com", 1)[1]
        calls: list[str] = []
        rules = {w.BASE + "/robots.txt": f"User-agent: *\nDisallow: {path}\n"}
        events, logs = run_crawl(fetch=make_fetch(rules, calls))
        self.assertNotIn(blocked, calls)  # never read
        self.assertNotIn(blocked, [e["source_url"] for e in events])
        self.assertEqual(len(events), len(everything) - (blocked in [e["source_url"] for e in everything]))
        self.assertTrue(any("robots.txt disallows the page" in l for l in logs))

    def assert_blocked(self, robots_result, code):
        with mock.patch.object(w, "robots_allows", return_value=robots_result), \
                mock.patch.object(w, "fetch_page") as fp:
            with self.assertRaises(w.SourceBlocked) as cm:
                w.crawl(make_settings(), lambda m: None)
        self.assertIn(code, str(cm.exception))
        fp.assert_not_called()  # nothing scraped

    def test_disallowed(self):
        self.assert_blocked((False, 0.0, "robots checked"), "ROBOTS_DISALLOWED")

    def test_cannot_be_confirmed(self):
        self.assert_blocked((False, 0.0, "robots unavailable: HTTP 429"), "ROBOTS_UNCONFIRMED")

    def test_crawl_delay_is_honoured(self):
        with mock.patch.object(w, "robots_allows", return_value=(True, 7.0, "robots checked")):
            self.assertEqual(w.check_robots(make_settings()), 7.0)

    def test_fetch_page_status_handling(self):
        class Http:
            def __init__(self, status):
                self.status = status

            def request(self, url):
                return self.status, "body", {}

        for status in (401, 403, 429):
            with self.assertRaises(w.SourceBlocked):
                w.fetch_page(Http(status), w.LISTING_URL)
        self.assertIsNone(w.fetch_page(Http(404), w.LISTING_URL))
        with self.assertRaises(RuntimeError):
            w.fetch_page(Http(500), w.LISTING_URL)
        self.assertEqual(w.fetch_page(Http(200), w.LISTING_URL), "body")

    def test_rate_limit_mid_run_stops_the_run(self):
        def fetch(http, url):
            if "details.php" in url:
                raise w.SourceBlocked("ACCESS_DENIED: HTTP 429 from example")
            return sample(PAGES[url])

        with self.assertRaises(w.SourceBlocked):
            run_crawl(fetch=fetch)


class LimitsAndOrderTests(unittest.TestCase):
    def test_max_events_per_run(self):
        events, _ = run_crawl(make_settings(max_events_per_run=2))
        self.assertEqual(len(events), 2)

    def test_priority_changes_order_only(self):
        cands = [w.Candidate(s, s, s) for s in ("a", "b", "c", "d")]
        self.assertEqual([c.slug for c in w.order_candidates(cands, "source_order", "c")], ["a", "b", "c", "d"])
        self.assertEqual([c.slug for c in w.order_candidates(cands, "popular_first", "c")], ["c", "a", "b", "d"])
        self.assertEqual([c.slug for c in w.order_candidates(cands, "balanced", "c,d")], ["c", "a", "d", "b"])
        self.assertEqual([c.slug for c in w.order_candidates(cands, "balanced", "")], ["a", "b", "c", "d"])
        for mode in ("source_order", "popular_first", "balanced"):
            self.assertEqual(sorted(c.slug for c in w.order_candidates(cands, mode, "c")), ["a", "b", "c", "d"])


class MenuTextRegressionTests(unittest.TestCase):
    """Real-run bug: a site-wide menu item 'Distances' was followed by 'For Organizers' and was parsed as the distance list."""

    def test_menu_labels_above_the_title_are_ignored(self):
        base = parse_fixture("detail_harbour-half-2099.html")
        html = sample("detail_harbour-half-2099.html").replace(
            "<nav>", "<nav><a>Distances</a><a>For Organizers</a><a>Location</a><a>Terrain</a>")
        self.assertEqual(w.parse_detail(html), base)

    def test_non_distance_text_is_never_kept_as_distances(self):
        self.assertEqual(w.plausible_distance_chips(["For Organizers"]), [])
        self.assertEqual(w.plausible_distance_chips(["5K", "Kids Run"]), ["5K", "Kids Run"])
        self.assertEqual(w.plausible_distance_chips(["Full", "Half"]), ["Full", "Half"])
        html = sample("detail_harbour-half-2099.html").replace(
            "<div>Distances</div><div>5K · 10K · Half · Full</div>", "<div>Distances</div><div>For Organizers</div>")
        e, _ = w.to_event(w.parse_detail(html), w.Candidate("harbour-half-2099", HARBOUR), make_settings())
        self.assertNotIn("distance", e)
        self.assertNotIn("For Organizers", json.dumps(e))


class FreeTextLabelTests(unittest.TestCase):
    """Real-run finding: an organizer typed a long free-text category label into the distance list."""

    LABEL = "1KM3 LAP WALKATHON (WALK WITH YOUR MOTHER – FATHER)"

    def event_with_chips(self, chips: str):
        html = sample("detail_city-night-run-2099.html").replace("<div>5K</div>", f"<div>{chips}</div>")
        e, _ = w.to_event(w.parse_detail(html), w.Candidate("c", f"{w.BASE}/details.php?slug=c"), make_settings())
        return e

    def test_long_free_text_label_is_dropped_everywhere(self):
        e = self.event_with_chips(self.LABEL)
        self.assertNotIn("distance", e)
        self.assertNotIn("WALKATHON", json.dumps(e))

    def test_clean_and_short_labels_are_kept(self):
        e = self.event_with_chips("5K · Kids Run · " + self.LABEL)
        self.assertEqual(e["distance"], ["5 km", "Kids Run"])
        self.assertIn("Kids Run", e["tags"])

    def test_usable_chip(self):
        self.assertTrue(w.usable_chip("10K"))
        self.assertTrue(w.usable_chip("Half"))
        self.assertTrue(w.usable_chip("Fun Run"))
        self.assertFalse(w.usable_chip(self.LABEL))


class MarkupChangeTests(unittest.TestCase):
    """Parsing is label-based, so cosmetic markup changes must not change the result."""

    def baseline(self):
        return parse_fixture("detail_harbour-half-2099.html")

    def test_different_tags(self):
        html = sample("detail_harbour-half-2099.html").replace("<div>", "<span class='x'>").replace("</div>", "</span>")
        self.assertEqual(w.parse_detail(html), self.baseline())

    def test_extra_wrappers_and_whitespace(self):
        html = sample("detail_harbour-half-2099.html").replace("<body>", "<body><main><div class='wrap'>\n\n").replace(
            "</body>", "</div></main></body>")
        self.assertEqual(w.parse_detail(html), self.baseline())

    def test_emoji_inside_labels_or_missing(self):
        html = sample("detail_harbour-half-2099.html").replace("<span>📅</span>", "").replace(
            "<div>Location</div>", "<div>📍 Location</div>")
        self.assertEqual(w.parse_detail(html), self.baseline())

    def test_inline_bold_around_official_website(self):
        html = sample("detail_harbour-half-2099.html").replace(
            "<strong>Official Website:</strong>", "Official Website: <b>").replace(
            "?utm_source=marathontracks&amp;utm_medium=referral</p>", "?utm_source=marathontracks&amp;utm_medium=referral</b></p>")
        self.assertEqual(w.parse_detail(html)["official_site"], "https://harbourhalf.example.org/")

    def test_similar_races_section_is_ignored(self):
        html = sample("detail_harbour-half-2099.html").replace(
            "Unrelated Race 2099 Delhi Delhi 5 Jan 2099",
            "Official Website: https://wrong.example Race day 5 Jan 2099")
        p = w.parse_detail(html)
        self.assertEqual(p["official_site"], "https://harbourhalf.example.org/")
        self.assertEqual(p["start"], dt.date(2099, 11, 14))


class DryRunAndPlatformTests(unittest.TestCase):
    def test_dry_run_never_writes_to_the_platform(self):
        out = io.StringIO()
        with mock.patch.object(w, "robots_allows", return_value=ROBOTS_OK), \
                mock.patch.object(w, "fetch_page", make_fetch()), \
                mock.patch.object(common.PlatformClient, "post", side_effect=AssertionError("platform write in dry-run")), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("real network call")), \
                contextlib.redirect_stdout(out):
            rc = w.run_dry(make_settings(), w.crawl, 2)
        self.assertEqual(rc, 0)
        self.assertIn("parsed_count=2", out.getvalue())

    def run_worker_with(self, push_body, claim=None):
        finish = mock.MagicMock()
        claim = {"id": 7} if claim is None else claim
        with mock.patch.object(w, "robots_allows", return_value=ROBOTS_OK), \
                mock.patch.object(w, "fetch_page", make_fetch()), \
                mock.patch.object(common.PlatformClient, "claim", return_value=claim or None), \
                mock.patch.object(common.PlatformClient, "log"), \
                mock.patch.object(common.PlatformClient, "progress"), \
                mock.patch.object(common.PlatformClient, "push_events", return_value=push_body) as push, \
                mock.patch.object(common.PlatformClient, "finish", finish), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = common.run_worker(make_settings(), w.crawl)
        return rc, finish, push

    def test_partial_success_is_counted_not_treated_as_failure(self):
        body = {"success": True, "message": "Events synchronized",
                "data": {"items": [{"operation": "created"}, {"operation": "updated"}],
                         "failed_count": 1, "errors": ["row 3: invalid date"]}}
        rc, finish, push = self.run_worker_with(body)
        self.assertEqual(rc, 0)
        tid, success, message, stats = finish.call_args.args[:4]
        self.assertTrue(success)
        self.assertTrue(message.startswith("SUCCESS"))
        self.assertEqual((stats["imported_count"], stats["updated_count"], stats["failed_count"]), (1, 1, 1))
        for event in push.call_args.args[0]:
            self.assertEqual(event["status"], "draft")

    def test_all_failed_batch_fails_the_task(self):
        body = {"message": "nope", "data": {"failed_count": 3, "errors": ["bad"]}}
        rc, finish, _ = self.run_worker_with(body)
        self.assertEqual(rc, 1)
        self.assertFalse(finish.call_args.args[1])
        self.assertIn("FAILED_PLATFORM_API", finish.call_args.args[2])

    def test_no_queued_task_exits_zero_without_scraping(self):
        with mock.patch.object(common.PlatformClient, "claim", return_value=None), \
                mock.patch.object(w, "crawl", side_effect=AssertionError("crawled without a task")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(common.run_worker(make_settings(), w.crawl), 0)

    def test_blocked_source_finishes_task_with_error_code(self):
        finish = mock.MagicMock()
        with mock.patch.object(w, "robots_allows", return_value=(False, 0.0, "robots unavailable: HTTP 429")), \
                mock.patch.object(common.PlatformClient, "claim", return_value={"id": 9}), \
                mock.patch.object(common.PlatformClient, "log"), \
                mock.patch.object(common.PlatformClient, "progress"), \
                mock.patch.object(common.PlatformClient, "push_events") as push, \
                mock.patch.object(common.PlatformClient, "finish", finish), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = common.run_worker(make_settings(), w.crawl)
        self.assertEqual(rc, 1)
        self.assertIn("ROBOTS_UNCONFIRMED", finish.call_args.args[2])
        push.assert_not_called()

    def test_logs_contain_no_secrets(self):
        _, logs = run_crawl()
        text = "\n".join(logs).lower()
        for needle in ("bearer", "token", "cookie", "authorization", "api_key"):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()


class OrganizerDateFixTests(unittest.TestCase):
    def make(self, name, start):
        return {"name_en": name, "start_date": start, "end_date": start, "tags": [], "raw_detail_text": ""}

    def test_wrong_date_is_corrected_to_the_organizers(self):
        e = self.make("Ahmedabad Half Marathon 2027", "2027-02-07")
        note = w.organizer_date_fix(e)
        self.assertEqual((e["start_date"], e["end_date"]), ("2027-03-07", "2027-03-07"))
        self.assertIn("date-corrected-organizer", e["tags"])
        self.assertIn("kalkisports.in", note)

    def test_no_change_once_marathontracks_has_another_date(self):
        e = self.make("Ahmedabad Half Marathon 2027", "2027-03-07")
        self.assertEqual(w.organizer_date_fix(e), "")

    def test_cognizant_new_delhi(self):
        e = self.make("COGNIZANT NEW DELHI MARATHON 2027", "2027-02-21")
        self.assertIn("nebsports.in", w.organizer_date_fix(e))
        self.assertEqual(e["start_date"], "2027-02-28")

    def test_news18_run_surat(self):
        e = self.make("NEWS18 RUN – SURAT 2027", "2027-01-24")
        self.assertIn("tesports.in", w.organizer_date_fix(e))
        self.assertEqual((e["start_date"], e["end_date"]), ("2027-01-31", "2027-01-31"))

    def test_other_races_untouched(self):
        e = self.make("Pune Half Marathon 2027", "2027-02-07")
        self.assertEqual(w.organizer_date_fix(e), "")
        self.assertEqual(e["start_date"], "2027-02-07")
