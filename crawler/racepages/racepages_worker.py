#!/usr/bin/env python3
"""Race pages worker: Indian races that are not on any listing website we crawl, read from their own pages.

How it works:
  races.json holds a checked list: for each race its page (the race's own website or its registration page), and
  the name, city, dates and distances confirmed on that page by a person. Each run re-reads every page and sends a
  race ONLY if its page still shows the race and the confirmed date. Otherwise it is skipped and logged
  ("date no longer on the page", "page gone"), so a moved or cancelled race is never sent with an old date.

One crawler for all of them: adding next year's edition or a new race is one entry in races.json, no code.
robots.txt is checked for every page; a site that can't be reached or answers 429/5xx is skipped for this run
(the other sites still run).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
for _path in (HERE, HERE.parent / "_shared"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from india_fields import is_registration_page, state_after_city, state_from_text  # noqa: E402
from event_worker_common import (  # noqa: E402
    EVENT_TYPES,
    HttpClient,
    Settings,
    date_in_range,
    event_source_name,
    field_completeness,
    load_settings,
    robots_allows,
    run_dry,
    run_worker,
    validate_event,
)

SOURCE_KEY = "racepages"
SOURCE_NAME = "India race pages"
ENV_PREFIX = "RACEPAGES"
LIST_FILE = HERE / "races.json"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
GENERIC = {"marathon", "half", "full", "run", "race", "ultra", "trail", "the", "of", "for", "and", "edition",
           "series", "festival", "challenge", "international", "india", "city", "season", "presents"}


def plain_text(html: str) -> str:
    """The page's words with their commas kept, for "Agra, Uttar Pradesh" (page_text() drops commas)."""
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html or "")
    return re.sub(r"&nbsp;|&#160;", " ", re.sub(r"<[^>]+>", " ", html))


def page_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html or "")
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    # "3rd January", and "3 rd January" / "3<sup>rd</sup>" where the suffix is set apart (lssports.in, Dec 17, 2026)
    text = re.sub(r"(\d)\s?(st|nd|rd|th)\b", r"\1", text.lower())
    return re.sub(r"[\s,]+", " ", text)


def date_forms(iso: str) -> list[str]:
    """Ways a page writes 2027-02-14: '14 feb 2027', 'february 14 2027', '14. feb. 2027', '14-02-2027', '14/02/2027',
    '2027-02-14'."""
    d = dt.date.fromisoformat(iso)
    full, short = MONTHS[d.month - 1], MONTHS[d.month - 1][:3]
    day, yy = d.day, d.year
    forms = [iso, f"{day:02d}-{d.month:02d}-{yy}", f"{day:02d}/{d.month:02d}/{yy}", f"{day}/{d.month}/{yy}",
             f"{day:02d}.{d.month:02d}.{yy}", f"{day}-{short}-{str(yy)[2:]}"]
    for mon in {full, short, "sept" if d.month == 9 else short}:
        forms += [f"{day} {mon} {yy}", f"{day:02d} {mon} {yy}", f"{mon} {day} {yy}", f"{mon} {day:02d} {yy}",
                  f"{day} {mon}. {yy}", f"{mon}. {day} {yy}", f"{day} of {mon} {yy}",
                  f"{day}. {mon}. {yy}", f"{day}. {mon} {yy}", f"{day:02d}. {mon}. {yy}"]
    return forms


def shows_date(text: str, iso: str) -> bool:
    if any(f in text for f in date_forms(iso)):
        return True
    d = dt.date.fromisoformat(iso)
    mon = MONTHS[d.month - 1][:3]
    # a range written once: "23 - 28 august 2027", "27-28 november 2027"
    # also '2 & 3 jan 2027' (the page's '&' may still be written '&amp;'), '29 and 30 may 2027', '2 to 3 jan 2027'
    return bool(re.search(rf"\b0?{d.day}\.?\s*(?:[-–&]|&amp;|and|to)\s*\d{{1,2}}\.?\s+{mon}[a-z]*\.?\s+{d.year}\b", text))


MONTH_WORDS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
               r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
LISTED_DATE = re.compile(  # '20 december 2026', '13-14 feb 2027', '15. jan. 2027', 'march 7 2027', '07/03/2027'
    rf"\b(\d{{1,2}})\.?(?:\s*[-–]\s*\d{{1,2}}\.?)?\s*(?:of\s+)?({MONTH_WORDS})\b\.?\s+(20\d\d)\b"
    rf"|\b({MONTH_WORDS})\b\.?\s+(\d{{1,2}})(?:\s*[-–]\s*\d{{1,2}})?\s+(20\d\d)\b"
    r"|\b(\d{1,2})[./-](\d{1,2})[./-](20\d\d)\b")


def listed_date(m: re.Match) -> dt.date | None:
    g = m.groups()
    month = (lambda word: next(i for i, name in enumerate(MONTHS, 1) if name.startswith(word[:3])))  # noqa: E731
    try:
        if g[0]:
            return dt.date(int(g[2]), month(g[1]), int(g[0]))
        if g[3]:
            return dt.date(int(g[5]), month(g[3]), int(g[4]))
        return dt.date(int(g[8]), int(g[7]), int(g[6]))
    except ValueError:
        return None


def date_follows(text: str, iso: str, anchor: str, window: int = 40) -> bool:
    """For a page that lists several races ('mumbai 20 december 2026 kochi 10 january 2027 ...'): true only when
    the first date written within `window` characters after the race's own word (date_after in races.json, usually
    its city) is its start date. The next race's date on the list never counts."""
    want = dt.date.fromisoformat(iso)
    for m in re.finditer(rf"\b{re.escape(anchor.lower())}\b", text):
        hit = LISTED_DATE.search(text, m.end(), m.end() + window)
        if hit and listed_date(hit) == want:
            return True
    return False


def jsonld_dates(html: str) -> set[str]:
    """Start dates of the events the page describes in its JSON-LD, as Indian dates (a time in UTC is moved to IST,
    so 2027-06-26T22:30:00Z counts as 27 June)."""
    out: set[str] = set()
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html or ""):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if not (isinstance(it, dict) and "Event" in str(it.get("@type", "")) and it.get("startDate")):
                continue
            raw = str(it["startDate"])
            try:
                when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if when.tzinfo:
                    when = when.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
                out.add(when.date().isoformat())
            except ValueError:
                out.add(raw[:10])
    return out


def name_words(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    return [w for w in words if len(w) > 2 and w not in GENERIC and not re.fullmatch(r"20\d\d|\d+", w)]


def shows_race(text: str, name: str) -> bool:
    words = name_words(name)
    return not words or sum(1 for w in words if w in text) >= max(1, (len(words) + 1) // 2)


def load_list(path: Path = LIST_FILE) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    races = data["races"] if isinstance(data, dict) else data
    for r in races:
        missing = [k for k in ("id", "name", "url", "city", "start_date") if not r.get(k)]
        if missing:
            raise ValueError(f"races.json entry {r.get('id') or r.get('name')!r} is missing {missing}")
        if r.get("event_type") and r["event_type"] not in EVENT_TYPES:
            raise ValueError(f"races.json entry {r['id']!r} has unknown event_type {r['event_type']!r}")
        if "date_after" in r and not str(r["date_after"]).strip():
            raise ValueError(f"races.json entry {r['id']!r} has an empty date_after")
    return races


def build_event(race: dict[str, Any], settings: Settings) -> dict[str, Any]:
    event: dict[str, Any] = {
        "source_id": f"{SOURCE_KEY}-{race['id']}"[:100],
        "source_name": event_source_name(SOURCE_KEY, SOURCE_NAME),
        "source_url": race["url"],
        "source_checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source_timezone": "Asia/Kolkata",
        "name_en": race["name"][:255],
        "country_code": "IN",
        "city": race["city"][:120],
        "start_date": race["start_date"],
        "end_date": race.get("end_date") or race["start_date"],
        "event_type": race.get("event_type") or "other",
        "event_format": "in_person",
        "official_url": race.get("official_url") or race["url"],
        "status": "draft",
        "tags": ["date-confirmed-on-page"],
    }
    if race.get("distances"):
        event["distance"] = list(race["distances"])
    if race.get("organizer"):
        event["organizer_name"] = race["organizer"][:180]  # the platform refuses a longer one
    province = state_from_text(race["city"])
    if province:
        event["province"] = province
    if is_registration_page(race["url"]) and len(race["url"]) <= 500:
        event["registration_url"] = race["url"]  # the race's page is where people register
    return event


def crawl(settings: Settings, log: Callable[[str], None], fixtures: dict[str, Path] | None = None,
          list_path: Path = LIST_FILE) -> list[dict[str, Any]]:
    races = load_list(list_path)
    log(f"List: {len(races)} races; range={settings.date_from}..{settings.date_to}")
    http = None if fixtures is not None else HttpClient(settings)
    last_hit: dict[str, float] = {}
    robots: dict[str, tuple[bool, float]] = {}
    events: dict[str, dict[str, Any]] = {}
    skipped: dict[str, int] = {}

    def skip(race: dict[str, Any], why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1
        if why != "outside_date_window":
            log(f"Skipped {race['id']}: {why}")

    for race in races:
        if len(events) >= settings.max_events_per_run:
            break
        if not date_in_range(race["start_date"], settings.date_from, settings.date_to):
            skip(race, "outside_date_window")
            continue
        if fixtures is not None:
            path = fixtures.get(race["id"])
            html = path.read_text(encoding="utf-8") if path else None
            if html is None:
                skip(race, "page gone")
                continue
        else:
            parts = urlparse(race["url"])
            origin = f"{parts.scheme}://{parts.netloc}"
            # robots.txt is applied to this page's own address: pages on one website can fall under different rules.
            if race["url"] not in robots:
                try:
                    ok, delay, _ = robots_allows(settings, origin, race["url"])
                except Exception:
                    ok, delay = False, 0.0
                robots[race["url"]] = (ok, max(delay, settings.sleep_seconds, 2.0))
            ok, delay = robots[race["url"]]
            if not ok:
                skip(race, "robots.txt does not allow it, or it can't be read")
                continue
            gap = delay - (time.time() - last_hit.get(origin, 0))
            if gap > 0:
                time.sleep(gap)
            last_hit[origin] = time.time()
            try:
                status, html, _ = http.request(race["url"])
            except Exception as exc:
                skip(race, f"couldn't open ({str(exc)[:40]})")
                continue
            if status != 200 or not html:
                skip(race, "page gone" if status in (404, 410) else f"HTTP {status}")
                continue
        text = page_text(html)
        if not shows_race(text, race["name"]):
            skip(race, "page no longer shows the race")
            continue
        anchor = race.get("date_after")
        if anchor:  # a page listing several races: the date must be the first one after this race's own word
            dated = date_follows(text, race["start_date"], anchor)
        else:
            dated = shows_date(text, race["start_date"]) or race["start_date"] in jsonld_dates(html)
        if not dated:
            skip(race, "confirmed date no longer on the page")
            continue
        event = build_event(race, settings)
        if "province" not in event:
            province = state_after_city(plain_text(html), race["city"])  # "Agra, Uttar Pradesh" on the race's page
            if province:
                event["province"] = province
        errors = validate_event(event, include_past=settings.include_past)
        if errors:
            skip(race, "invalid: " + ", ".join(errors))
            continue
        events.setdefault(event["source_id"], event)
    log(f"Accepted {len(events)}; skipped {skipped}")
    result = list(events.values())
    log(field_completeness(result))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="India race pages worker")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Read the pages and print, no platform writes")
    mode.add_argument("--claim-only", action="store_true", help="Claim one platform task and run it")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--fixture", action="append", default=[], metavar="ID=FILE",
                        help="Saved page for one race id (dry run only, repeatable)")
    args = parser.parse_args()
    if args.fixture and not args.dry_run:
        parser.error("fixtures are only allowed with --dry-run")
    fixtures = {k: Path(v) for k, _, v in (f.partition("=") for f in args.fixture)} if args.fixture else None
    settings = load_settings(__file__, SOURCE_KEY, SOURCE_NAME, ENV_PREFIX)
    if args.claim_only:
        return run_worker(settings, crawl)
    try:
        return run_dry(settings, lambda st, log: crawl(st, log, fixtures), max(0, args.limit))
    except (RuntimeError, ValueError) as exc:
        print(f"Safely stopped: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
