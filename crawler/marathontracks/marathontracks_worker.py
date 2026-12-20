#!/usr/bin/env python3
"""MarathonTracks worker for the World Endurance platform (contract 2026-07).

v1 collects FACTS ONLY: name, dates, place, distances, event type, registration
status, fee floor, organizer name and links. Free text (about/summary), images,
elevation and organizer contact details (emails/phones) are deliberately not
collected: the source's terms bar copying content without written permission.

    python marathontracks_worker.py --dry-run --limit 3
    python marathontracks_worker.py --claim-only
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import time
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared"
if str(SHARED) not in sys.path:
    sys.path.insert(0, str(SHARED))

from bs4 import BeautifulSoup  # noqa: E402
from india_fields import state_from_text  # noqa: E402
from event_worker_common import (  # noqa: E402
    HttpClient,
    Settings,
    clean_text,
    country_code,
    event_source_name,
    load_settings,
    robots_allows,
    run_dry,
    run_worker,
    stable_id,
    validate_event,
)

SOURCE_KEY = "marathontracks"
SOURCE_NAME = "MarathonTracks"
ENV_PREFIX = "MARATHONTRACKS"

BASE = "https://www.marathontracks.com"
LISTING_URL = f"{BASE}/marathons.php"
DETAIL_URL = BASE + "/details.php?slug={slug}"

MON = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
MONTHS = {m: i for i, m in enumerate(MON.split("|"), start=1)}

# Exact badge text -> platform enum. Anything else is omitted (never guessed).
REGISTRATION_BADGES = {
    "reg. open": "open",
    "early bird": "open",
    "closing soon": "open",
    "registration closed": "closed",
    "completed": "closed",
    "coming soon": "unknown",
}
TERRAIN_TO_COURSE = {"road": "road", "trail": "trail", "mountain": "mountain", "mixed": "mixed"}
NAMED_DISTANCES_KM = {
    "full": 42.195, "marathon": 42.195, "full marathon": 42.195,
    "half": 21.0975, "half marathon": 21.0975,
}
# Headings that start the "other races" part of a page; nothing after them belongs to this race.
STOP_TITLES = {"similar marathons", "upcoming races near you", "this race has ended", "you might also like"}

_LEAD = re.compile(r"^[^\w₹]+")
_DOMAIN = re.compile(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?", re.I)
_FEE = re.compile(r"(?:₹\s?([\d,]+)\s+onward|from\s+₹\s?([\d,]+))", re.I)


class SourceBlocked(RuntimeError):
    """Raised to stop the whole run (robots, access denied, rate limited). Message starts with an error code."""


@dataclass
class Candidate:
    slug: str
    url: str
    card: str = ""


# --------------------------------------------------------------------------
# HTTP, robots, throttling
# --------------------------------------------------------------------------
class Throttle:
    def __init__(self, seconds: float):
        self.seconds = max(0.0, seconds)
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self.seconds - (time.monotonic() - self._last)
            if remaining > 0:
                time.sleep(remaining)
        self._last = time.monotonic()


def check_robots(settings: Settings) -> float:
    """Return the crawl delay to honour, or raise SourceBlocked. Fails closed."""
    delay = 0.0
    for target in (LISTING_URL, DETAIL_URL.format(slug="example")):
        allowed, crawl_delay, note = robots_allows(settings, BASE, target)
        if not allowed:
            if note.startswith("robots unavailable"):
                raise SourceBlocked(f"ROBOTS_UNCONFIRMED: {note}")
            raise SourceBlocked(f"ROBOTS_DISALLOWED: robots.txt does not allow {urlparse(target).path}")
        delay = max(delay, crawl_delay)
    return delay


def fetch_page(http: HttpClient, url: str) -> str | None:
    """GET a page. None for 404/410; SourceBlocked for 401/403/429; RuntimeError otherwise."""
    status, body, _ = http.request(url)
    if status in (401, 403, 429):
        raise SourceBlocked(f"ACCESS_DENIED: HTTP {status} from {urlparse(url).netloc}")
    if status in (404, 410):
        return None
    if status >= 400:
        raise RuntimeError(f"HTTP_{status}")
    return body


try:  # checks one page against robots.txt rules already read (newer shared code)
    from event_worker_common import robots_rules_allow  # noqa: E402
except ImportError:  # older shared code: the standard library's parser instead
    robots_rules_allow = None

_NOT_READ = object()


def page_allowed(http: HttpClient, settings: Settings, url: str) -> bool:
    """Does robots.txt allow this page? robots.txt is read once per run (kept on this run's HttpClient) and every page
    is checked against it. No robots.txt (404/410) means no rules (RFC 9309); if it can't be read, the run stops."""
    from urllib import robotparser

    rules = getattr(http, "_robots_rules", _NOT_READ)
    if rules is _NOT_READ:
        try:
            rules = fetch_page(http, BASE + "/robots.txt") or ""
        except SourceBlocked:
            raise
        except Exception as exc:
            raise SourceBlocked(f"ROBOTS_UNCONFIRMED: robots.txt could not be read again ({str(exc)[:80]})") from exc
        try:
            http._robots_rules = rules
        except AttributeError:
            pass
    if not rules:
        return True
    if robots_rules_allow is not None:
        return robots_rules_allow(rules, settings.user_agent, url)
    parser = robotparser.RobotFileParser()
    parser.parse(rules.splitlines())
    return parser.can_fetch(settings.user_agent, url)


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------
def lines_of(soup: BeautifulSoup) -> list[str]:
    return [l for l in soup.get_text("\n", strip=True).split("\n") if l]


def norm(text: str) -> str:
    """Label comparison: drop leading emoji/symbols, lowercase."""
    return _LEAD.sub("", text).strip().lower()


def after(lines: list[str], label: str, n: int = 1) -> list[str]:
    target = label.lower()
    for i, line in enumerate(lines):
        if norm(line) == target:
            return lines[i + 1: i + 1 + n]
    return []


KNOWN_LABELS = {
    "race day", "location", "distances", "terrain", "certification", "organizer details",
    "about the race", "at a glance", "total elevation gain",
}


def is_boundary(line: str) -> bool:
    """A line that cannot be a field value: a known label or a bare emoji/symbol."""
    key = norm(line)
    return key == "" or key in KNOWN_LABELS


def value_after(lines: list[str], label: str) -> str:
    """The single line after a label, or '' when the label has no value (never borrows the next field's)."""
    got = after(lines, label)
    return got[0] if got and not is_boundary(got[0]) else ""


def values_after(lines: list[str], label: str, limit: int) -> list[str]:
    target = label.lower()
    for i, line in enumerate(lines):
        if norm(line) == target:
            out: list[str] = []
            for nxt in lines[i + 1: i + 1 + limit]:
                if is_boundary(nxt):
                    break
                out.append(nxt)
            return out
    return []


def _d(day: str, mon: str, year: str) -> dt.date:
    return dt.date(int(year), MONTHS[mon], int(day))


def parse_dates(text: str) -> tuple[dt.date | None, dt.date | None]:
    """'31 Oct 2026', '30 to 31 Oct 2026', '30 Oct to 2 Nov 2026', '30 Oct 2026 to 1 Nov 2026'."""
    t = re.sub(r"\s+", " ", text or "")
    sep = r"(?:to|–|-)"
    try:
        if m := re.search(rf"(\d{{1,2}}) ({MON}) (\d{{4}}) {sep} (\d{{1,2}}) ({MON}) (\d{{4}})", t):
            return _d(m[1], m[2], m[3]), _d(m[4], m[5], m[6])
        if m := re.search(rf"(\d{{1,2}}) ({MON}) {sep} (\d{{1,2}}) ({MON}) (\d{{4}})", t):
            return _d(m[1], m[2], m[5]), _d(m[3], m[4], m[5])
        if m := re.search(rf"(\d{{1,2}}) {sep} (\d{{1,2}}) ({MON}) (\d{{4}})", t):
            return _d(m[1], m[3], m[4]), _d(m[2], m[3], m[4])
        if m := re.search(rf"(\d{{1,2}}) ({MON}) (\d{{4}})", t):
            d = _d(m[1], m[2], m[3])
            return d, d
    except ValueError:  # e.g. 31 Feb
        return None, None
    return None, None


def clean_url(url: str) -> str | None:
    """http(s) only, tracking parameters removed."""
    url = url.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    p = urlparse(url)
    if not p.netloc:
        return None
    query = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_")]
    return urlunparse(p._replace(query=urlencode(query)))


def distance_km(label: str) -> float | None:
    low = label.strip().lower()
    if low in NAMED_DISTANCES_KM:
        return NAMED_DISTANCES_KM[low]
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:k|km|kms)", low):
        return float(m[1])
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:mi|mile|miles)", low):
        return round(float(m[1]) * 1.609344, 4)
    return None


def format_km(km: float) -> str:
    return f"{km:.4f}".rstrip("0").rstrip(".") + " km"


def plausible_distance_chips(chips: list[str]) -> list[str]:
    """Distance labels contain a digit or a named distance ('Full', 'Half'). Menu text like 'For Organizers' does not."""
    ok = any(re.search(r"\d", c) or c.strip().lower() in NAMED_DISTANCES_KM for c in chips)
    return chips if ok else []


def usable_chip(chip: str) -> bool:
    """A clean distance, or a short plain label ('Kids Run'). Long organizer free text is dropped, never reinterpreted."""
    return distance_km(chip) is not None or (len(chip) <= 30 and "(" not in chip)


def normalize_distances(chips: list[str]) -> list[str]:
    out: list[str] = []
    for chip in filter(usable_chip, chips):
        km = distance_km(chip)
        value = format_km(km) if km else chip
        if value and value not in out:
            out.append(value)
    return out


def classify_event_type(name: str, chips: list[str], terrain: str) -> str:
    text = " ".join([name, terrain, *chips]).lower()
    if re.search(r"triathlon|duathlon|aquathlon", text):
        return "triathlon"
    if re.search(r"\bcycl(?:e|ing|othon|athon)\b|\bbike\b|gran fondo", text):
        return "cycling"
    kms = [k for k in (distance_km(c) for c in chips) if k]
    longest = max(kms) if kms else 0.0
    if longest > 42.5 or "ultra" in text:
        return "ultra"
    if "trail" in text:
        return "trail"
    if 42.0 <= longest <= 42.5:
        return "marathon"
    if 21.0 <= longest <= 21.2 and "ultra" not in text:
        return "half_marathon"
    return "other"  # e.g. 5K/10K/25K road events: no standard platform type, so no guess


# MarathonTracks also lists non-endurance events. Accept only race-related entries,
# and never treat generic site metadata such as "Road" as evidence of a race.
_NON_ENDURANCE_RE = re.compile(
    r"\b(?:art|color(?:ing)?|colour(?:ing)?|drawing|painting|sketch(?:ing)?|"
    r"quiz|dance|singing|music|photography|chess|esports|e-sports|"
    r"coding|hackathon|science\s+fair)\b", re.I
)
_ENDURANCE_RE = re.compile(
    r"\b(?:marathon|ultramarathon|ultra|half[ -]?marathon|half|trail[ -]?run|"
    r"running|runner(?:s)?|run|walk|walkathon|race|road[ -]?race|"
    r"triathlon|duathlon|aquathlon|swim(?:ming|athon)?|cycl(?:e|ing|othon|athon)|"
    r"bike|biking|gran[ -]?fondo|randonneur|brevet|\d+(?:\.\d+)?\s?(?:km|k|mi))\b",
    re.I,
)


def is_endurance_event(p: dict[str, Any]) -> bool:
    """Require race evidence and exclude clear non-sport competitions.

    Neither a listing under /marathons.php nor the site's "Road" terrain badge
    is proof that an event is an endurance sport.
    """
    name = clean_text(p.get("name") or "")
    chips = p.get("chips") or []
    if _NON_ENDURANCE_RE.search(name):
        return False
    # A named event (e.g. Kolkata 25K) or race/distance categories (e.g. 5K)
    # are explicit signals. Generic road/trail metadata alone is ignored.
    return bool(_ENDURANCE_RE.search(name) or any(
        _ENDURANCE_RE.search(chip) or distance_km(chip) is not None for chip in chips
    ))


def organizer_info(lines: list[str]) -> tuple[str | None, str | None]:
    """Organizer business name and website. Emails/phones are never kept."""
    for i, line in enumerate(lines):
        if norm(line) != "organizer details":
            continue
        name = site = None
        for cand in lines[i + 1: i + 8]:
            if cand.startswith(("✓", "✔")):
                continue
            tokens = [t.strip() for t in re.split(r"\s*·\s*", cand)]
            has_email = any("@" in t for t in tokens)
            web = next((t for t in tokens if "@" not in t and _DOMAIN.fullmatch(t)), None)
            if has_email or web:
                site = site or (clean_url(web) if web else None)
            elif re.fullmatch(r"[A-Z]{1,3}", cand):
                continue  # avatar initials
            elif name is None:
                name = cand
        return name, site
    return None, None


def official_site_from_about(html: str) -> str | None:
    """Look for an 'Official Website: https://...' mention. Only the URL is kept, never the text."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup.find_all(["strong", "b", "em", "i", "u", "a", "mark"]):
        t.unwrap()
    soup.smooth()
    lines = lines_of(soup)
    stop = next((i for i, l in enumerate(lines) if norm(l) in STOP_TITLES), len(lines))
    m = re.search(r"Official Website:?\s*(https?://[^\s)\]]+)", " ".join(lines[:stop]), re.I)
    return clean_url(m[1].rstrip(".,;")) if m else None


def content_start(lines: list[str], h1) -> int:
    """Index of the race title in the page's text lines (labels in the menu above it must be ignored)."""
    if h1 is None:
        return 0
    title = lines_of(BeautifulSoup(str(h1), "html.parser"))
    for i in range(len(lines) - len(title) + 1):
        if title and lines[i: i + len(title)] == title:
            return i
    return 0


def parse_detail(html: str) -> dict[str, Any]:
    """Extract raw facts from one race page. Pure function, no network."""
    soup = BeautifulSoup(html, "html.parser")
    all_lines = lines_of(soup)
    h1 = soup.find("h1")
    name = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    lines = all_lines[content_start(all_lines, h1):]

    start, end = parse_dates(value_after(lines, "Race day"))

    loc = values_after(lines, "Location", 2)
    if len(loc) >= 2:
        city, tail = loc[0].strip(), loc[1]
    elif len(loc) == 1 and "," in loc[0]:
        city, tail = "", loc[0]  # 'State, Country' with the city line missing
    else:
        city, tail = (loc[0].strip() if loc else ""), ""
    state = country = ""
    if tail:
        parts = [p.strip() for p in tail.split(",") if p.strip()]
        if len(parts) >= 2:
            state, country = ", ".join(parts[:-1]), parts[-1]
        elif parts and country_code(parts[0]):
            country = parts[0]
        elif parts:
            state = parts[0]  # no country shown: leave country empty, never guess

    dist_line = value_after(lines, "Distances")
    if re.match(r"\d+\s+categor", dist_line, re.I):
        dist_line = ""  # that is the '3 categories · from ₹…' summary, not the distance list
    chips = plausible_distance_chips([c.strip() for c in dist_line.split("·") if c.strip()])
    terrain = value_after(lines, "Terrain").strip()
    cert = value_after(lines, "Certification").strip()
    if cert.lower().startswith("not certified") or not re.search(r"\w", cert):
        cert = ""

    badge = next((norm(l) for l in all_lines if norm(l) in REGISTRATION_BADGES), "")  # badge sits above the h1

    price_min = None
    for line in lines:
        if m := _FEE.search(line):
            price_min = int((m[1] or m[2]).replace(",", ""))
            break

    org_name, org_site = organizer_info(lines)
    # The page's own "Register on official site" button. Only one address, and only a full web address.
    register = set()
    for a in soup.find_all("a", href=True):
        if re.match(r"\s*register on\b", a.get_text(" ", strip=True), re.I):
            try:
                register.add(clean_url(urljoin(BASE, a["href"])) or "")
            except ValueError:  # a malformed address: no link, the race itself is still read
                continue
    register.discard("")
    return {
        "name": name, "start": start, "end": end, "city": city, "state": state, "country": country,
        "chips": chips, "terrain": terrain, "certification": cert, "badge": badge,
        "price_min": price_min, "official_site": official_site_from_about(html),
        "organizer_name": org_name, "organizer_site": org_site,
        "register_link": register.pop() if len(register) == 1 else "",
    }


def parse_listing(html: str) -> tuple[list[Candidate], bool]:
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[Candidate] = []
    seen: set[str] = set()
    for a in soup.select('a[href*="details.php"]'):
        u = urlparse(urljoin(BASE, a["href"]))
        slug = (parse_qs(u.query).get("slug") or [""])[0].strip()
        if not u.path.endswith("/details.php") or not slug or slug in seen:
            continue
        seen.add(slug)
        out.append(Candidate(slug, DETAIL_URL.format(slug=quote(slug, safe="-_.~")), a.get_text(" ", strip=True)))
    has_next = any(a.get_text(" ", strip=True).lower().startswith("next") for a in soup.select("a[href]"))
    return out, has_next


# --------------------------------------------------------------------------
# Mapping to the platform contract
# --------------------------------------------------------------------------
def in_window(settings: Settings, start: str, end: str) -> bool:
    """latest: still running or upcoming inside the window. backfill: wholly inside the (past) window."""
    if settings.mode == "backfill":
        return start >= settings.date_from and end <= settings.date_to
    return end >= settings.date_from and start <= settings.date_to


def to_event(p: dict[str, Any], cand: Candidate, settings: Settings) -> tuple[dict[str, Any] | None, str]:
    """Return (event, "") or (None, reason). Nothing is guessed: missing facts are omitted or reject the event."""
    if not is_endurance_event(p):
        return None, "non-endurance event"
    if not p["start"]:
        return None, "invalid or missing start_date"
    end = p["end"] or p["start"]
    if end < p["start"]:
        return None, "reversed dates"

    official = p["official_site"] or p["organizer_site"] or cand.url
    event: dict[str, Any] = {
        "source_id": stable_id(SOURCE_KEY, cand.slug),
        "source_name": event_source_name(SOURCE_KEY, SOURCE_NAME),
        "source_url": cand.url,
        "source_checked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "name_en": p["name"],
        "country_code": country_code(p["country"]),
        "city": p["city"],
        "start_date": p["start"].isoformat(),
        "end_date": end.isoformat(),
        "event_type": classify_event_type(p["name"], p["chips"], p["terrain"]),
        "official_url": official,
        "status": "draft",
    }
    if event.get("country_code") == "IN":
        event["source_timezone"] = "Asia/Kolkata"
    distances = normalize_distances(p["chips"])
    if distances:
        event["distance"] = distances
    tags: list[str] = []
    for tag in [p["state"], p["terrain"].lower(), *filter(usable_chip, p["chips"])]:
        if tag and tag not in tags:
            tags.append(tag)
    if tags:
        event["tags"] = tags[:12]
    if re.search(r"virtual", " ".join([p["name"], *p["chips"]]), re.I):
        event["event_format"] = "virtual"
    else:
        event["event_format"] = "in_person"
    if p["badge"]:
        event["registration_status"] = REGISTRATION_BADGES[p["badge"]]
    if p["price_min"] is not None:
        event["price_min"] = p["price_min"]
        event["price_currency"] = "INR"
    if p["terrain"].lower() in TERRAIN_TO_COURSE:
        event["course_type"] = TERRAIN_TO_COURSE[p["terrain"].lower()]
    if p["organizer_name"]:
        event["organizer_name"] = p["organizer_name"][:180]
    province = state_from_text(p.get("state", ""))
    if province:
        event["province"] = province
    if p.get("register_link") and len(p["register_link"]) <= 500:
        event["registration_url"] = p["register_link"]
    if p["certification"]:
        event["certification_type"] = p["certification"]  # official_certified is never set

    errors = validate_event(event, include_past=settings.include_past)
    if errors:
        return None, ", ".join(errors)
    if not in_window(settings, event["start_date"], event["end_date"]):
        return None, f"outside {settings.mode} date window"
    return event, ""


# --------------------------------------------------------------------------
# Crawl
# --------------------------------------------------------------------------
def order_candidates(cands: list[Candidate], mode: str, seed_terms: str) -> list[Candidate]:
    """Priority only changes processing ORDER; no candidate is ever dropped or scored."""
    terms = [t.strip().lower() for t in seed_terms.split(",") if t.strip()]
    if mode == "source_order" or not terms:
        return list(cands)
    hot = [c for c in cands if any(t in c.card.lower() or t in c.slug for t in terms)]
    rest = [c for c in cands if c not in hot]
    if mode == "popular_first":
        return hot + rest
    interleaved: list[Candidate] = []
    for h, r in zip_longest(hot, rest):
        interleaved.extend(c for c in (h, r) if c is not None)
    return interleaved


def discover(http: HttpClient, throttle: Throttle, settings: Settings, log: Callable[[str], None]) -> list[Candidate]:
    found: list[Candidate] = []
    seen: set[str] = set()
    for page in range(settings.start_page, settings.start_page + settings.max_pages):
        url = LISTING_URL if page == 1 else f"{LISTING_URL}?page={page}"
        if not page_allowed(http, settings, url):
            log(f"Listing page {page}: robots.txt disallows it, stopping")
            break
        throttle.wait()
        html = fetch_page(http, url)
        if html is None:
            log(f"Listing page {page}: not found, stopping")
            break
        cards, has_next = parse_listing(html)
        new = [c for c in cards if c.slug not in seen]
        seen.update(c.slug for c in new)
        found.extend(new)
        log(f"Page {page}: parsed {len(cards)} candidate events ({len(new)} new)")
        if not new or not has_next:
            break
    return found


# Dates MarathonTracks lists wrongly, checked by hand against the organizer's own website (Dec 1, 2026).
# words in the race name (lower case): (date MarathonTracks shows, organizer start, organizer end, organizer site)
ORGANIZER_DATES: dict[str, tuple[str, str, str, str]] = {
    "ahmedabad half marathon": ("2027-02-07", "2027-03-07", "2027-03-07", "kalkisports.in"),
    "cognizant new delhi marathon": ("2027-02-21", "2027-02-28", "2027-02-28", "nebsports.in"),
    # Dec 2, 2026: TE Sports hosts the News18 Run series registration ("Presented by News18 Gujarati") and says
    # 31 January 2027; India Running agrees.
    "news18 run surat": ("2027-01-24", "2027-01-31", "2027-01-31", "tesports.in"),
}


def organizer_date_fix(event: dict) -> str:
    """Use the organizer's date where MarathonTracks shows a wrong one. Applies only while the listing still shows
    the old date, so a later correction on MarathonTracks is never overridden."""
    name = re.sub(r"[^a-z0-9]+", " ", (event.get("name_en") or "").lower())
    for key, (wrong, start, end, site) in ORGANIZER_DATES.items():
        if key in name and event.get("start_date") == wrong:
            listed = f"{event['start_date']}..{event['end_date']}"
            event["start_date"], event["end_date"] = start, end
            tags = event.setdefault("tags", [])
            if "date-corrected-organizer" not in tags:
                tags.append("date-corrected-organizer")
            note = f"Date corrected to the organizer's website ({site}); the listing said {listed}."
            event["raw_detail_text"] = ((event.get("raw_detail_text") or "") + "\n" + note).strip()
            return note
    return ""


def crawl(settings: Settings, log: Callable[[str], None]) -> list[dict[str, Any]]:
    delay = check_robots(settings)
    throttle = Throttle(max(settings.sleep_seconds, delay))
    http = HttpClient(settings)

    candidates = order_candidates(
        discover(http, throttle, settings, log),
        os.environ.get("CRAWLER_PRIORITY_MODE", "balanced"),
        os.environ.get("CRAWLER_PRIORITY_SEED_TERMS", ""),
    )
    max_fetches = max(1, int(os.environ.get(f"{ENV_PREFIX}_MAX_DETAIL_FETCHES", settings.max_events_per_run * 2)))

    events: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    for cand in candidates[:max_fetches]:
        if len(events) >= settings.max_events_per_run:
            break
        if not page_allowed(http, settings, cand.url):
            skipped["robots_disallowed"] = skipped.get("robots_disallowed", 0) + 1
            log(f"Skipped {cand.slug}: robots.txt disallows the page")
            continue
        throttle.wait()
        try:
            html = fetch_page(http, cand.url)
            if html is None:
                reason = "page not found"
                event = None
            else:
                event, reason = to_event(parse_detail(html), cand, settings)
        except SourceBlocked:
            raise
        except Exception as exc:  # one bad page must not kill the run
            event, reason = None, f"parse/fetch error: {type(exc).__name__}"
        if event:
            note = organizer_date_fix(event)
            if note:
                log(f"{cand.slug}: {note}")
            events.append(event)
        else:
            skipped[reason] = skipped.get(reason, 0) + 1
            log(f"Skipped {cand.slug}: {reason}")
    log(f"Validated {len(events)} events; skipped {sum(skipped.values())} {skipped or ''}".strip())
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="parse and print; never calls the platform")
    parser.add_argument("--claim-only", action="store_true", help="claim one platform task, crawl, push, finish")
    parser.add_argument("--limit", type=int, default=0, help="max events in a dry run")
    args = parser.parse_args()

    settings = load_settings(__file__, SOURCE_KEY, SOURCE_NAME, ENV_PREFIX)
    if args.dry_run:
        try:
            return run_dry(settings, crawl, max(0, args.limit))
        except SourceBlocked as exc:
            print(f"STOPPED: {exc}")
            return 2
    if args.claim_only:
        return run_worker(settings, crawl)
    parser.error("choose --dry-run or --claim-only")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
