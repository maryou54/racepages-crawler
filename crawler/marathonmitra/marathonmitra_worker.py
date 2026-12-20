#!/usr/bin/env python3
"""MarathonMitra event worker.

MarathonMitra granted permission to collect its public event listings.

How it works:
  1. Read https://marathonmitra.com/sitemap.xml to discover /events/<slug> pages.
  2. For each event page, read the schema.org "SportsEvent" JSON-LD block the
     site publishes for search engines.
  3. Map those fields to the platform's event contract; put the long
     "About This Event" text into raw_detail_text for the platform's AI queue.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html as html_lib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib import robotparser
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared"
if str(SHARED) not in sys.path:
    sys.path.insert(0, str(SHARED))

from india_fields import state_from_text  # noqa: E402
from event_worker_common import (  # noqa: E402
    HttpClient,
    Settings,
    clean_text,
    date_in_range,
    event_source_name,
    field_completeness,
    load_settings,
    robots_allows,
    run_dry,
    run_worker,
    validate_event,
)

try:  # added to crawler/_shared by the shared robots.txt PR
    from event_worker_common import RobotsUnreachable  # noqa: E402
except ImportError:  # older shared library: keep the previous behaviour
    RobotsUnreachable = RuntimeError

try:  # checks one page against robots.txt rules already read (newer shared code)
    from event_worker_common import robots_rules_allow  # noqa: E402
except ImportError:  # older shared code: the standard library's parser instead
    robots_rules_allow = None

# Rate limited or server trouble: stop the run. A 401/403 on one page is logged and skipped.
ACCESS_DENIED_RE = re.compile(r"^HTTP (429|5\d\d)\b")

SOURCE_KEY = "marathonmitra"
SOURCE_NAME = "MarathonMitra"
ENV_PREFIX = "MARATHONMITRA"
BASE_URL = "https://marathonmitra.com"
SITEMAP_URL = f"{BASE_URL}/sitemap.xml"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
# The sitemap lists only about 100 event pages; the upcoming list (robots.txt allows /events) has them all.
LISTING_URL = f"{BASE_URL}/events?status=upcoming&page={{page}}"

# India Standard Time is UTC+5:30. Used to turn the site's UTC timestamps
# back into the local calendar date of the race.
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

EVENT_URL_RE = re.compile(r"^https://marathonmitra\.com/events/([a-z0-9][a-z0-9-]*)/?$", re.I)
JSON_LD_RE = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"\+?\d[\d\s-]{8,}\d")
URL_IN_TEXT_RE = re.compile(r"https?://(?:wa\.me|api\.whatsapp\.com)/\S+", re.I)


# ---------------------------------------------------------------------------
# Step 1: discovery
# ---------------------------------------------------------------------------

def parse_sitemap(xml_text: str) -> list[str]:
    """Return unique /events/<slug> URLs from the sitemap, in sitemap order."""
    urls: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"<loc>\s*(.*?)\s*</loc>", xml_text, re.S | re.I):
        url = html_lib.unescape(raw).strip().rstrip("/")
        if not EVENT_URL_RE.match(url):
            continue  # skips /events (the listing), /virtual-events/..., /stories/..., etc.
        if url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


LISTING_LINK_RE = re.compile(r'href="((?:https://marathonmitra\.com)?/events/[a-z0-9][a-z0-9-]*)/?"', re.I)
PAGE_COUNT_RE = re.compile(r"Page\s*(?:<!--.*?-->\s*)*(\d+)\s*(?:<!--.*?-->\s*)*of\s*(?:<!--.*?-->\s*)*(\d+)", re.I | re.S)


def parse_listing(page_html: str) -> tuple[list[str], int]:
    """Event page URLs on one upcoming-events list page, and the page count it shows (0 if not shown)."""
    urls: list[str] = []
    for href in LISTING_LINK_RE.findall(page_html or ""):
        url = (href if href.startswith("http") else BASE_URL + href).rstrip("/")
        if EVENT_URL_RE.match(url) and url not in urls:
            urls.append(url)
    count = PAGE_COUNT_RE.search(page_html or "")
    return urls, int(count.group(2)) if count else 0


def read_robots_rules(http: HttpClient) -> str | None:
    """robots.txt as text, read once per run so that every page can be checked against it without asking the site
    again. None when the site publishes none (4xx: no rules, RFC 9309). robots_allows has already stopped the run if
    robots.txt can't be reached or disallows /events/; if it can't be read now, the run stops the same way."""
    try:
        return http.get_text(ROBOTS_URL)
    except Exception as exc:
        status = re.match(r"HTTP (\d{3})", str(exc))
        if status and 400 <= int(status.group(1)) < 500:
            return None
        raise RobotsUnreachable(f"BLOCKED_ROBOTS: robots.txt could not be read again ({str(exc)[:80]}); "
                                "nothing more was fetched.") from exc


def page_allowed(rules: str | None, user_agent: str, url: str) -> bool:
    """Whether robots.txt lets this crawler read this page. No robots.txt (None) means no rules."""
    if rules is None:
        return True
    if robots_rules_allow is not None:
        return robots_rules_allow(rules, user_agent, url)
    parser = robotparser.RobotFileParser()
    parser.parse(rules.splitlines())
    return parser.can_fetch(user_agent, url)


def discover_listing(http: HttpClient, settings: Settings, delay: float, log: Callable[[str], None],
                     may_read: Callable[[str], bool] | None = None) -> list[str]:
    """Read the upcoming-events list page by page (capped by max_pages). When a page shows the page count
    ("Page 1 of 15"), every page up to it is read; without a count, a page that adds nothing new ends the list. If a
    link turned up on two pages of one read, the list shifted while it was being read (races added or removed), so
    races may have moved past the pages already read: the list is read once more."""
    allowed, _, note = robots_allows(settings, BASE_URL, LISTING_URL.format(page=1))
    if not allowed:
        log(f"Upcoming list skipped: robots.txt ({note})")
        return []
    found: list[str] = []
    fetches = 0

    def read_once() -> tuple[int, int, bool]:
        """One read of the list. Returns (pages read, links seen twice in this read, whether a robots stop happened)."""
        nonlocal fetches
        seen: set[str] = set()
        repeats = 0
        last = max(1, settings.max_pages)
        counted = False  # whether any page so far showed the page count
        page = 1
        while page <= last:
            if may_read is not None and not may_read(LISTING_URL.format(page=page)):
                log(f"Upcoming list page {page}: robots.txt disallows it; stopping the list here")
                return page - 1, repeats, True
            if fetches:
                time.sleep(delay)
            fetches += 1
            try:
                page_html = http.get_text(LISTING_URL.format(page=page))
            except RuntimeError as exc:
                if ACCESS_DENIED_RE.match(str(exc)):   # rate limited or server trouble: stop, as for event pages
                    raise RuntimeError(f"SOURCE_ACCESS_DENIED_OR_UNAVAILABLE: list page {page}: {str(exc)[:120]}") from exc
                log(f"Upcoming list page {page}: fetch failed ({str(exc)[:100]}); stopping the list here")
                return page - 1, repeats, True
            urls, count = parse_listing(page_html)
            if not urls:
                break
            new = [u for u in urls if u not in found]
            if count:
                last, counted = min(last, count), True
            elif not new and not counted:
                break  # no page count: a page with nothing new is the end of the list
            repeats += sum(1 for u in urls if u in seen)
            seen.update(urls)
            found.extend(new)
            page += 1
        return page - 1 if page > 1 else 1, repeats, False

    pages, repeats, stopped = read_once()
    log(f"Upcoming list: {len(found)} event pages from {pages} list page(s)")
    if repeats and not stopped:
        before = len(found)
        log(f"Upcoming list: {repeats} link(s) appeared on two pages, so the list moved while it was read; reading it again")
        read_once()
        log(f"Upcoming list, second read: {len(found) - before} more event page(s), {len(found)} in all")
    return found


def slug_from_url(url: str) -> str:
    match = EVENT_URL_RE.match(url.strip().rstrip("/"))
    return match.group(1).lower() if match else ""


def make_source_id(slug: str, start_date: str) -> str:
    """Stable ID. Slugs without a year (e.g. 'ironman-703-goa') get the race year
    appended, so next year's edition becomes a separate event."""
    if not slug:
        return ""
    if not re.search(r"(19|20)\d{2}", slug) and re.match(r"\d{4}-", start_date or ""):
        slug = f"{slug}-{start_date[:4]}"
    return f"{SOURCE_KEY}-{slug}"[:100]


# ---------------------------------------------------------------------------
# Step 2: reading one event page
# ---------------------------------------------------------------------------

def _iter_json_ld_objects(value: Any):
    """JSON-LD can be one object, a list of objects, or an object with @graph."""
    if isinstance(value, list):
        for item in value:
            yield from _iter_json_ld_objects(item)
    elif isinstance(value, dict):
        yield value
        if isinstance(value.get("@graph"), list):
            yield from _iter_json_ld_objects(value["@graph"])


def _has_type(obj: dict[str, Any], wanted: str) -> bool:
    types = obj.get("@type")
    if isinstance(types, str):
        types = [types]
    return isinstance(types, list) and wanted in types


def find_sports_event(page_html: str) -> dict[str, Any] | None:
    """Find the top-level schema.org SportsEvent among all JSON-LD blocks."""
    for block in JSON_LD_RE.findall(page_html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue  # one broken block shouldn't stop us reading the others
        for obj in _iter_json_ld_objects(data):
            if _has_type(obj, "SportsEvent") and obj.get("name") and obj.get("startDate"):
                return obj
    return None


def extract_about_text(page_html: str, limit: int = 20000) -> str:
    """Visible text between 'About This Event' and 'Venue & Location',
    with organizer emails, phone numbers and WhatsApp links removed."""
    no_scripts = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", page_html, flags=re.S | re.I)
    with_breaks = re.sub(r"<(br|/p|/div|/li|/h\d)\b[^>]*>", "\n", no_scripts, flags=re.I)
    lines = [clean_text(line) for line in with_breaks.split("\n")]
    text = "\n".join(line for line in lines if line)
    start = text.find("About This Event")
    if start < 0:
        return ""
    end = text.find("Venue & Location", start)
    body = text[start + len("About This Event"): end if end > 0 else None].strip()
    body = URL_IN_TEXT_RE.sub("[link removed]", body)
    body = EMAIL_RE.sub("[email removed]", body)
    body = PHONE_RE.sub("[phone removed]", body)
    return body[:limit]


# ---------------------------------------------------------------------------
# Registration status from the page's own words (added Dec 2, 2026)
# ---------------------------------------------------------------------------

MONTH_NUMBERS = {
    name: number
    for number, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
         ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"),
         ("nov", "november"), ("dec", "december")],
        start=1,
    )
    for name in names
}
REGISTRATION_CLOSED_RE = re.compile(r"\bregistrations?\s+(?:(?:is|are|has\s+been|have\s+been|now)\s+)*closed\b", re.I)
REGISTRATION_OPEN_RE = re.compile(
    r"\bregistrations?\s+(?:(?:is|are|now)\s+)*open\b(?!\s+(?:on|from|soon|shortly)\b)", re.I)
REGISTRATION_DEADLINE_RE = re.compile(
    r"\b(?:last\s+date\s+(?:of|for)\s+registrations?|registrations?\s+(?:closing|close|end|last)\s+date"
    r"|registrations?\s+(?:will\s+)?(?:closes?|ends?)|registration\s+deadline)\b", re.I)
EARLY_BIRD_RE = re.compile(r"early[\s-]*bird", re.I)


def page_today() -> dt.date:
    """The crawler's own "today" (event_worker_common.today), which the offline tests freeze."""
    import event_worker_common

    return dt.date.fromisoformat(event_worker_common.today())


def leading_date(text: str, race_day: dt.date) -> dt.date | None:
    """The date at the start of `text`: ': December 1st, 2026, or till ...', ' on 15th Dec', ' 01/12/2026'.
    Numbers are read day first, as India writes them. A date without a year is the last such day on or before
    the race. Returns None when the text doesn't start with a date."""
    s = re.sub(r"^[\s:,–—-]*(?:(?:is|on|by|till|until|upto|up\s+to|before)\s+)*", "", text, flags=re.I)
    m = re.match(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([A-Za-z]{3,9})\.?,?(?:\s+(\d{4}))?\b", s)
    if m:
        day, month, year = m.group(1), m.group(2), m.group(3)
    else:
        m = re.match(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?(?:\s+(\d{4}))?\b", s)
        if m:
            month, day, year = m.group(1), m.group(2), m.group(3)
        else:
            m = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b", s)
            if not m:
                return None
            day, month, year = m.group(1), m.group(2), m.group(3)
    month_number = int(month) if month.isdigit() else MONTH_NUMBERS.get(month.lower())
    if not month_number:
        return None
    try:
        if year:
            return dt.date(int(year) + (2000 if len(year) == 2 else 0), month_number, int(day))
        guess = dt.date(race_day.year, month_number, int(day))
        return guess if guess <= race_day else dt.date(race_day.year - 1, month_number, int(day))
    except ValueError:
        return None


def registration_status_from_text(text: str, race_day: str, today: dt.date | None = None) -> str:
    """'open' or 'closed' only where the page says so in words; '' otherwise. Never from a Register button or an
    "in stock" tag: these pages show both whether or not entries are still taken. A stated last date of
    registration that has passed means closed; a future one alone says nothing (a race can fill up first).
    Early-bird deadlines and lines about a single category are ignored, and so is a race already over."""
    try:
        race = dt.date.fromisoformat(race_day)
    except (TypeError, ValueError):
        return ""
    today = today or page_today()
    if not text or race < today:
        return ""

    def whole_race(match: re.Match) -> bool:
        before = text[max(0, match.start() - 30):match.start()]
        after = text[match.end():match.end() + 40]
        return not EARLY_BIRD_RE.search(before) and not re.search(r"categor|\bfor\s+(?:the\s+)?\d", after, re.I)

    if any(whole_race(m) for m in REGISTRATION_CLOSED_RE.finditer(text)):
        return "closed"
    for m in REGISTRATION_DEADLINE_RE.finditer(text):
        if whole_race(m):
            last_day = leading_date(text[m.end():m.end() + 60], race)
            if last_day and last_day < today:
                return "closed"
    if any(whole_race(m) for m in REGISTRATION_OPEN_RE.finditer(text)):
        return "open"
    return ""


FEE_AMOUNT = r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:rs\b\.?|inr\b|/-)"
FEE_RE = re.compile(
    r"\b(?:registration\s+fees?|entry\s+fees?|race\s+fees?|participation\s+fees?|fees?|price)\s*"
    r"(?:\([^)\n]{0,30}\)\s*)?[:–-]?\s*(?:" + FEE_AMOUNT + ")", re.I)
PRICE_RANGE_RE = re.compile(
    r"\bprice\s+range\s*[:–-]?\s*(?:" + FEE_AMOUNT + r")\s*(?:–|-|to)\s*(?:" + FEE_AMOUNT + ")", re.I)
EARLY_BIRD_FEE_RE = re.compile(r"early[\s-]*bird[^₹\n\d]{0,25}(?:" + FEE_AMOUNT + r")([^\n)]{0,60})", re.I)
OFFER_END_RE = re.compile(r"\b(?:till|until|upto|up\s+to|by|before|valid\s+till|ends?(?:\s+on)?)\b", re.I)


def fee_value(match: re.Match, group: int) -> float | None:
    raw = match.group(group) or match.group(group + 1)
    try:
        value = float(raw.replace(",", ""))
    except (AttributeError, ValueError):
        return None
    return value if 0 <= value <= 100_000 else None


def fees_from_text(text: str, race_day: str, today: dt.date | None = None) -> list[float]:
    """Each category's fee as the page lists it, before GST ("Registration Fee: ₹1,500 + GST", "Price:
    ₹1,399 (30% off)"). A shown discount price is the price, so it counts. An early-bird price counts while its
    stated end date hasn't passed; past it, or with no end date, it is left out. Prize money and other amounts
    without a fee label are never read. A free category is dropped when others cost money."""
    try:
        race = dt.date.fromisoformat(race_day)
    except (TypeError, ValueError):
        return []
    if not text:
        return []
    today = today or page_today()
    fees: list[float] = []
    for m in FEE_RE.finditer(text):
        if EARLY_BIRD_RE.search(text[max(0, m.start() - 20):m.start()]):
            continue  # an early-bird price: judged below, with its end date
        value = fee_value(m, 1)
        if value is not None:
            fees.append(value)
    for m in PRICE_RANGE_RE.finditer(text):
        fees.extend(v for v in (fee_value(m, 1), fee_value(m, 3)) if v is not None)
    for m in EARLY_BIRD_FEE_RE.finditer(text):
        value, tail = fee_value(m, 1), m.group(3) or ""
        end = OFFER_END_RE.search(tail)
        ends = leading_date(tail[end.end():], race) if end else None
        if value is not None and ends and ends >= today:
            fees.append(value)
    if any(fee > 0 for fee in fees):
        fees = [fee for fee in fees if fee > 0]
    return fees


# ---------------------------------------------------------------------------
# Step 3: mapping to the platform contract
# ---------------------------------------------------------------------------

def local_date(value: Any) -> str:
    """'2026-11-01T00:00:00.000Z' -> '2026-11-01' as the race-day date in India.

    Converting to IST matters: if the site ever stores local midnight as
    '2026-10-31T18:30:00Z', slicing the first 10 characters would give the
    wrong day."""
    text = clean_text(value)
    if not text:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        return moment.date().isoformat()
    return moment.astimezone(IST).date().isoformat()


# Distance labels -> km. Same code in every India crawler, same rules as the approved MarathonTracks crawler.
_NUM_KM = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:k|km|kms|kilomet(?:er|re)s?)\b", re.I)
_NUM_MI = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:mi|mile|miles)\b", re.I)


def kms_in(label: str) -> list[float]:
    """Every distance a category label or line names: '10K, HM & Full Marathon' -> [10.0, 21.0975, 42.195]."""
    label = " ".join(str(label or "").split())
    found = [float(m[1]) for m in _NUM_KM.finditer(label)]
    found += [round(float(m[1]) * 1.609344, 4) for m in _NUM_MI.finditer(label)]
    if re.search(r"\bhalf[- ]?marathon\b|\b1/2\s*marathon\b|\bHM\b", label, re.I):
        found.append(21.0975)
    if re.search(r"\bfull[- ]?marathon\b|\bFM\b", label, re.I) or label.casefold() == "marathon":
        found.append(42.195)
    out = []
    for km in found:
        if not 0 < km <= 2000:
            continue
        km = 42.195 if 42.0 <= km <= 42.5 else 21.0975 if 21.0 <= km <= 21.2 else km
        if km not in out:
            out.append(km)
    return sorted(out)


def km_label(km: float) -> str:
    return f"{km:.4f}".rstrip("0").rstrip(".") + " km"


def parse_km(value: Any) -> float | None:
    """'21.1 km' -> 21.0975, '5K' -> 5.0, 'Half Marathon' -> 21.0975, 'Kids Run' -> None."""
    kms = kms_in(clean_text(value))
    return kms[-1] if kms else None


def distances_km(event_ld: dict[str, Any]) -> list[float]:
    subs = event_ld.get("subEvent")
    if isinstance(subs, dict):
        subs = [subs]
    found: list[float] = []
    for sub in subs if isinstance(subs, list) else []:
        if isinstance(sub, dict):
            km = parse_km(sub.get("distance")) or parse_km(sub.get("name"))
            if km is not None and km not in found:
                found.append(km)
    return sorted(found)


# Race type. Same rule in every India crawler, as in the approved MarathonTracks crawler: the longest race decides,
# so a "Marathon" whose longest race is 10 km is "other", and half + 32 km is "other" too. No distance, no guess.
_MULTISPORT = re.compile(r"\b(?:tri|du|aqua)athlon\b|\bironman\b", re.I)
_CYCLING = re.compile(r"\b(?:bi)?cycl(?:e|es|ing|ist|ists|othon|athon)\b|\bbike\b|\bbrevet\b|\bgran ?fondo\b|\bvelo(?:thon)?\b", re.I)


def classify_event_type(name: str, kms: list[float]) -> str:
    """'Tata Steel Marathon' with only 5K/10K races is 'other', and a 25K race is not a half marathon."""
    low = name.casefold()
    if _MULTISPORT.search(low):
        return "triathlon"
    if _CYCLING.search(low):
        return "cycling"
    longest = max(kms) if kms else 0.0
    if longest > 42.5 or "ultra" in low:
        return "ultra"
    if "trail" in low:
        return "trail"
    if 42.0 <= longest <= 42.5:
        return "marathon"
    if 21.0 <= longest <= 21.2:
        return "half_marathon"
    return "other"


def attendance_to_format(value: Any) -> str:
    mode = clean_text(value)
    if mode.endswith("OnlineEventAttendanceMode"):
        return "virtual"
    if mode.endswith("MixedEventAttendanceMode"):
        return "hybrid"
    return "in_person"


def distance_tag(km: float) -> str:
    """The short label runners use: 5.0 -> '5K', 21.0975 -> '21.1K', 42.195 -> '42.2K'."""
    return f"{round(km, 1):g}K"


def _http_url(value: Any) -> str:
    url = clean_text(value)
    return url if urlparse(url).scheme in {"http", "https"} else ""


REGISTER_BUTTON = re.compile(r'<a\b[^>]*\baria-label\s*=\s*"Register for event"[^>]*>', re.I)
HREF = re.compile(r'\bhref\s*=\s*"([^"]*)"', re.I)


def registration_link(page_html: str, page_url: str = "") -> str:
    """Where the page's own "Register Now" button (aria-label "Register for event") sends people, e.g. a konfhub.com
    or allevents.in page. Only a full web address, and only when every such button on the page agrees."""
    links = set()
    for tag in REGISTER_BUTTON.findall(page_html or ""):
        href = HREF.search(tag)
        url = _http_url(html_lib.unescape(href.group(1))) if href else ""
        if url and len(url) <= 500 and url.rstrip("/") != page_url.rstrip("/"):
            links.add(url)
    return links.pop() if len(links) == 1 else ""


INDIA_STATES = {
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh", "goa", "gujarat", "haryana",
    "himachal pradesh", "jharkhand", "karnataka", "kerala", "madhya pradesh", "maharashtra", "manipur", "meghalaya",
    "mizoram", "nagaland", "odisha", "orissa", "punjab", "rajasthan", "sikkim", "tamil nadu", "telangana", "tripura",
    "uttar pradesh", "uttarakhand", "west bengal", "andaman and nicobar islands", "dadra and nagar haveli",
    "daman and diu", "jammu and kashmir", "jammu & kashmir", "ladakh", "lakshadweep", "ncr",
}


def city_from_address(*parts: Any) -> str:
    """Some pages leave addressLocality empty but write the city inside the venue address, e.g.
    "Gandhi Maidan, Durgapur, West Bengal 713201, India". Take the last part that isn't the country, a state or a
    PIN code. Returns "" when nothing clean is left (we never guess)."""
    for part in parts:
        bits = [re.sub(r"\s*-?\s*\b\d{6}\b\s*", " ", b).strip(" .") for b in clean_text(part).split(",")]
        bits = [b for b in bits if b and b.lower() not in INDIA_STATES and b.lower() != "india"]
        if bits and len(bits) > 1:
            city = re.sub(r"^(?:near|nr\.?|opp\.?|behind)\s+", "", bits[-1], flags=re.I)
            city = re.sub(r"\s+(?:district|dist\.?)$", "", city, flags=re.I).strip()
            if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,39}", city):
                return city
    return ""


def map_event(event_ld: dict[str, Any], page_url: str, about_text: str = "") -> dict[str, Any] | None:
    """Turn one SportsEvent JSON-LD object into a platform event dict.
    Returns None when a required fact is missing (we never guess)."""
    slug = slug_from_url(page_url)
    name = clean_text(event_ld.get("name"))
    start_date = local_date(event_ld.get("startDate"))
    end_date = local_date(event_ld.get("endDate")) or start_date
    if not slug or not name or not start_date:
        return None

    location = event_ld.get("location") if isinstance(event_ld.get("location"), dict) else {}
    address = location.get("address") if isinstance(location.get("address"), dict) else {}
    organizer = event_ld.get("organizer") if isinstance(event_ld.get("organizer"), dict) else {}

    country = clean_text(address.get("addressCountry")).upper()
    country = {"INDIA": "IN", "IND": "IN"}.get(country, country)
    city = clean_text(address.get("addressLocality"))
    city_from_venue = False
    if not city:
        city = city_from_address(address.get("streetAddress"), location.get("name"))
        city_from_venue = bool(city)
    kms = distances_km(event_ld)
    canonical = page_url.strip().rstrip("/")

    event: dict[str, Any] = {
        "source_id": make_source_id(slug, start_date),
        "source_name": event_source_name(SOURCE_KEY, SOURCE_NAME),
        "source_url": canonical,
        "source_checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source_timezone": "Asia/Kolkata",
        "name_en": name[:255],
        "country_code": country if re.fullmatch(r"[A-Z]{2}", country) else "",
        "city": city[:120],
        "start_date": start_date,
        "end_date": end_date,
        "event_type": classify_event_type(name, kms),
        "event_format": attendance_to_format(event_ld.get("eventAttendanceMode")),
        "official_url": _http_url(organizer.get("url")) or canonical,
        "tags": [distance_tag(km) for km in kms],
        "status": "draft",
    }
    if kms:
        event["distance"] = [km_label(km) for km in kms]
    if city_from_venue:
        event["tags"].append("city-from-venue-address")
    organizer_name = clean_text(organizer.get("name"))
    if organizer_name:
        event["organizer_name"] = organizer_name[:180]
    # The state only when the page's own address names it ("..., Mussoorie, Uttarakhand, India 248179").
    province = state_from_text(clean_text(address.get("streetAddress")), clean_text(address.get("addressLocality")),
                               clean_text(address.get("addressRegion")))
    if province:
        event["province"] = province
    if about_text:
        event["raw_detail_text"] = about_text
        # The platform caps raw_detail_source at 120 characters; a long page URL would reject the whole event.
        event["raw_detail_source"] = canonical if len(canonical) <= 120 else SOURCE_KEY
        event["raw_detail_status"] = "pending"
    # offers.price is never used: the site shows "0" even when the page lists fees. The fee lines are read.
    fees = fees_from_text(about_text, start_date)
    if fees:
        event["price_min"], event["price_max"], event["price_currency"] = min(fees), max(fees), "INR"
    status = registration_status_from_text(about_text, start_date)
    if status:
        event["registration_status"] = status
    # Not mapped: images (no reuse permission), coordinates (none given).
    return event


# Dates the source lists wrongly, checked by hand against the organizer's own website (Dec 1, 2026).
# name (lower case, punctuation as spaces): (date the source shows, organizer start, organizer end, organizer site)
ORGANIZER_DATES: dict[str, tuple[str, str, str, str]] = {
    "sbi green marathon mumbai 2027": ("2027-02-28", "2027-02-21", "2027-02-21", "greenmarathon.in"),
    "ahmedabad half marathon 2027": ("2027-02-07", "2027-03-07", "2027-03-07", "kalkisports.in"),
    "healthon half marathon 2026 prayagraj": ("2026-12-06", "2027-01-10", "2027-01-10", "inexthealthon.com"),
    "jbg durgapur marathon 2027": ("2027-01-10", "2027-01-17", "2027-01-17", "jbgdurgapurmarathon.com"),
    "the jumping gorilla mountain trail run 2027": ("2027-01-17", "2027-01-22", "2027-01-24", "thejumpinggorilla.com"),
    "anjaneri ultra trail 6th edition": ("2026-12-05", "2026-12-06", "2026-12-06", "runbuddies.club"),
}

# MarathonMitra also lists some races abroad and still marks them as India (e.g. TCS Sydney Marathon).
OUTSIDE_INDIA = re.compile(r"\b(sydney|melbourne|dubai|abu dhabi|london|berlin|boston|chicago|new york|tokyo|paris|"
                           r"singapore|kathmandu|colombo|dhaka|bangkok|kuala lumpur|doha|muscat|cape town|amsterdam|"
                           r"valencia|athens)\b", re.I)


def organizer_date_fix(event: dict) -> str:
    """Correct a date the source lists wrongly, when the organizer's own website (checked by hand) shows another.
    Applies only while the source still shows the wrong date, so it never overrides a later correction there."""
    key = re.sub(r"[^a-z0-9]+", " ", (event.get("name_en") or "").lower()).strip()
    fix = ORGANIZER_DATES.get(key)
    if not fix or event.get("start_date") != fix[0]:
        return ""
    listed = f"{event['start_date']}..{event['end_date']}"
    event["start_date"], event["end_date"] = fix[1], fix[2]
    tags = event.setdefault("tags", [])
    if "date-corrected-organizer" not in tags:
        tags.append("date-corrected-organizer")
    note = f"Date corrected to the organizer's website ({fix[3]}); the listing said {listed}."
    event["raw_detail_text"] = ((event.get("raw_detail_text") or "") + "\n" + note).strip()
    return note


# ---------------------------------------------------------------------------
# Step 4: the crawl loop
# ---------------------------------------------------------------------------

def crawl(settings: Settings, log: Callable[[str], None], http: HttpClient | None = None) -> list[dict[str, Any]]:
    http = http or HttpClient(settings)

    allowed, crawl_delay, note = robots_allows(settings, BASE_URL, f"{BASE_URL}/events/example")
    log(f"robots: {note}; allowed={allowed}; crawl_delay={crawl_delay}")
    if not allowed:
        if getattr(settings, "robots_unreachable", False):
            raise RobotsUnreachable(f"BLOCKED_ROBOTS: robots.txt could not be read ({note}); nothing was fetched.")
        raise RuntimeError("BLOCKED_ROBOTS: robots.txt disallows or could not confirm /events/ for this user agent.")
    delay = max(float(crawl_delay or 0), settings.sleep_seconds)
    rules = read_robots_rules(http)  # read once; every page below is checked against it

    def may_read(url: str) -> bool:
        return page_allowed(rules, settings.user_agent, url)

    if may_read(SITEMAP_URL):
        urls = parse_sitemap(http.get_text(SITEMAP_URL))
    else:
        urls = []
        log("Sitemap skipped: robots.txt disallows it")
    log(f"Sitemap lists {len(urls)} event pages; mode={settings.mode}; range={settings.date_from}..{settings.date_to}")
    listed = discover_listing(http, settings, delay, log, may_read=may_read)
    urls = list(dict.fromkeys(listed + urls))
    log(f"Event pages to read (upcoming list + sitemap, without repeats): {len(urls)}")

    events: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, url in enumerate(urls):
        if len(events) >= settings.max_events_per_run:
            break
        if not may_read(url):
            log(f"Skipped {url}: robots.txt disallows the page")
            continue
        if index:
            time.sleep(delay)
        try:
            page_html = http.get_text(url)
        except RuntimeError as exc:
            if ACCESS_DENIED_RE.match(str(exc)):
                raise RuntimeError(f"SOURCE_ACCESS_DENIED_OR_UNAVAILABLE: {url}: {str(exc)[:120]}") from exc
            log(f"Skipped {url}: fetch failed ({str(exc)[:120]})")
            continue

        event_ld = find_sports_event(page_html)
        if event_ld is None:
            log(f"Skipped {url}: no SportsEvent JSON-LD")
            continue
        event = map_event(event_ld, url, extract_about_text(page_html))
        if event is None:
            log(f"Skipped {url}: missing name or start date")
            continue
        link = registration_link(page_html, url)
        if link:
            event["registration_url"] = link
        if event["source_id"] in seen_ids:
            continue
        if not date_in_range(event["start_date"], settings.date_from, settings.date_to):
            continue  # latest vs backfill is decided by the date window
        errors = validate_event(event, include_past=settings.include_past)
        if event["end_date"] < event["start_date"]:
            errors.append("end_date before start_date")
        if errors:
            log(f"Skipped {event['source_id']}: {', '.join(errors)}")
            continue
        if OUTSIDE_INDIA.search(f"{event.get('name_en') or ''} {event.get('city') or ''}"):
            log(f"Skipped {event['source_id']}: outside India")
            continue
        seen_ids.add(event["source_id"])
        note = organizer_date_fix(event)
        if note:
            log(f"{event['source_id']}: {note}")
        events.append(event)

    log(field_completeness(events))
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description="MarathonMitra event worker")
    parser.add_argument("--dry-run", action="store_true", help="Parse and print without pushing")
    parser.add_argument("--claim-only", action="store_true", help="Claim one platform task and run it")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    settings = load_settings(__file__, SOURCE_KEY, SOURCE_NAME, ENV_PREFIX)
    if args.dry_run:
        try:
            return run_dry(settings, crawl, max(0, args.limit))
        except RuntimeError as exc:
            print(exc)
            return 1
    if args.claim_only:
        return run_worker(settings, crawl)
    parser.error("choose --dry-run or --claim-only")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
