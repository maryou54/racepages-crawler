#!/usr/bin/env python3
"""Weekly check of the India crawlers. Read-only: nothing is sent to the platform and nothing is pushed.

  1. Gets the newest code of each India crawler from GitHub (main or fix/shared-robots; a crawler that is on neither,
     from its own branch, marked "not merged yet"). A new India crawler folder is found and run without changing this
     file: any crawler folder that isn't the China team's and whose worker mentions India.
  2. Runs all of them side by side as a dry run with no cap: robots.txt obeyed, each crawler's own waits.
  3. Alerts: a crawler that failed, found nothing, or found half as many races as last week; since Dec 17, 2026
     also one that lost at least 10 races (and 10% of its races) that haven't happened yet.
  4. Changes since last week: races whose date or city changed, and races that disappeared while still upcoming.
  5. Duplicates: the same race from two crawlers (normal) and the same race twice from one crawler (to check).
  6. Coverage against RacesIndia's list, counted the same way as on Dec 1, plus the matches checked by hand.
  7. Accuracy: every listing's own page is read again (does it still show our date, city and distances?), and races
     that two of our websites list with different dates are named.
  8. Our dates, cities and distances against the organizers' own websites.
  9. New races for the race pages crawler: every race still missing is searched again (Tavily, 3 searches each, up to
     10 pages read), and pages that show its date next to its name are listed for Claude to check by hand.
Accuracy comes first, not speed: it reads every page, at least 2 seconds apart on each website.
Since Dec 7, 2026 (weekly_more.py, sites_watch.py):
 10. A verdict at the top: what needs attention (on GitHub Actions the run is then marked failed, so GitHub emails
     Mark) and notes. Attention: a crawler failed, found nothing or half as many, or lost 10+ upcoming races; a field
     a crawler used to fill and mostly doesn't now; listings the platform's own validation would newly turn away; a
     race on the benchmark list we had last week that hasn't happened yet and is gone; dates right on fewer than 90% of
     pages (or 5 points down); terms that became stricter, or robots.txt blocking pages we read.
 11. What changed in crawlers-repo's crawler code since the last run.
 12. Each crawler's fields (state, distances, price, organizer, links ...), as a share of its races.
 13. Terms and robots.txt watch over every source website, against last week.
 14. A trend line per saved week. And RacesIndia's year-only addresses keep counting after Jan 1 (coverage.py).

    cd Event_Count && python weekly_check.py               # about 2 hours; leave the tab open
Asks for your GitHub token (to get the newest code) and your Tavily key; both are hidden and kept only in memory.
Writes the report to aaa_for_claude/weekly-report-<date>.txt, at the top of the Files panel: attach it for Claude.
Also writes aaa_for_claude/summary-for-sales-<date>.txt: the week's numbers in plain words, for sales to forward.
(A copy and the data for next week's comparison stay in Event_Count/weekly/<date>/.)
On GitHub Actions it runs by itself every Sunday night with no questions (ci/weekly_ci.sh; see README.txt).
"""
from __future__ import annotations

import collections
import contextlib
import datetime as dt
import getpass
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
WEEKS = HERE / "weekly"
FOR_CLAUDE = Path.home() / "workspace" / "aaa_for_claude"   # at the top of the Files panel
TODAY = dt.date.today()
INDIA = ["athlenic", "audaxindia", "bergmantri", "bookmyrace", "indiarunning", "itf", "marathonmitra",
         "marathontracks", "myraceindia", "nebsports", "racepages", "tesports", "trailrunning"]
# The China team's crawlers: never run here, even if they mention India.
CHINA = {"chinarun", "utms", "triathlon_basts", "active", "worldathletics", "worldtriathlon", "example",
         "marathonguide", "runsignup", "worldsmarathons", "zstong", "zuicool"}
INDIA_SIGNS = re.compile(r"\bIndia\b|\bINR\b|Asia/Kolkata|\+05:30")
CHINA_SIGNS = re.compile(r"\bChina\b|\bCNY\b|\bRMB\b|Asia/Shanghai|\+08:00|[一-鿿]")
MERGED = ("origin/main", "origin/fix/shared-robots")
MAX_MINUTES = 90                 # a crawler still running after this is stopped and reported
SEARCHES_PER_RACE = 3
PAGES_PER_RACE = 10

# RacesIndia races we can't collect, so they are not searched for.
CANT = [(r"^devils-circuit", "Devils Circuit: its terms ban crawling"),
        (r"^jumping-gorilla-mountain-trail-national-championship", "Zen Mountain: its terms ban crawling"),
        (r"zen-?mountain", "Zen Mountain: its terms ban crawling"),
        (r"^mothers-day-run-dehradun", "Dehradun Mother's Day run: robots.txt blocks it"),
        (r"yoddha", "The Yoddha Race: Spectacom (Devils Circuit's company); its terms ban crawling"),
        (r"^himalayanxtri", "held in Nepal")]
# On RacesIndia's lists but held outside India; coverage.py's India filter misses them. Left out of every total.
NOT_INDIA = [r"^himalayanxtri"]
# Matches the automatic count gets wrong. They are never counted.
WRONG = {"jumping-gorilla-mountain-trail-national-championship":
         "our Jumping Gorilla trail run is not Zen Mountain's national championship"}
# RacesIndia races we do collect under another name, checked by hand (Dec 1-2, 2026). Each counts only while its
# event is still among this week's races: crawler ("" = any), name and city patterns, date (start of the ISO date).
HAND = [
    {"race": "thane-half-marathon/", "why": "Dosti Thane Half Marathon, Dec 6, 2026", "name": r"thane half marathon"},
    {"race": "burj-100-mountain-ultra-championship/", "why": "Burj on Trail Running India (Burj 100 is its 100-mile race)",
     "source": "trailrunning", "name": r"\bburj\b"},
    {"race": "kalsubai-vertical-challenge/", "why": "the Deccan Ultra's Kalsubai vertical race (MarathonMitra)",
     "source": "marathonmitra", "name": r"deccan ultra"},
    {"race": "hanumangarh-epic/", "why": "Hanumangarh Epic (race pages)", "source": "racepages", "name": r"hanumangarh"},
    {"race": "eaa-tri-challenge-3-0/", "why": "EAA Pune Triathlon (race pages); RacesIndia still uses the 2023 name",
     "source": "racepages", "name": r"eaa pune triathlon"},
    {"race": "pinkathon/", "why": "Pinkathon's 2027 season (race pages)", "source": "racepages", "name": r"pinkathon",
     "date": "2027"},
    {"race": "bergman-ozar-pune-triathlon-and-swimathon/", "why": "Bergman Ozar Pune (the Bergman crawler, merged Dec 3)",
     "source": "bergmantri", "name": r"bergman", "date": "2027"},
    {"race": "cyclone-cycling-club-brevets/2026-december-11", "why": "Ahmedabad's Audax ride that day (its only club)",
     "source": "audaxindia", "city": r"ahmedabad", "date": "2026-12-11"},
    {"race": "deccan-wanderers-brevets/2026-december-12", "why": "Ahmednagar's Audax rides that day (its only club)",
     "source": "audaxindia", "city": r"ahmednagar", "date": "2026-12-12"},
    {"race": "lakshya-randonneurs-brevets/2026-december-13", "why": "the Audax ride GAJRAULA 200 that day",
     "source": "audaxindia", "name": r"gajraula", "date": "2026-12-13"},
    {"race": "duliajan-cycling-club-brevets/", "why": "Duliajan Cycling Club's 600 BRM, Dec 12, 2026 (Audax India)",
     "source": "audaxindia", "text": r"duliajan", "date": "2026-12"},
    # Dec 7, 2026: races already in race pages that the automatic count misses (another name or place)
    {"race": "goa-marathon/", "why": "Putzmeister Goa Marathon (race pages, goamarathon.org); not the I-Run Goa Marathon",
     "source": "racepages", "name": r"putzmeister goa marathon", "date": "2027"},
    {"race": "tigerman-triathlon-and-duathlon-nagpur/", "why": "Tigerman Triathlon and Duathlon at Ramtek, Nagpur "
     "district (race pages, tigerman.in)", "source": "racepages", "name": r"tigerman triathlon", "date": "2027"},
    {"race": "la-ultra/", "why": "La Ultra The High, Leh (race pages)", "source": "racepages", "name": r"\bla ultra\b",
     "date": "2027"},
    {"race": "den-den-swim/2027-january", "why": "Den Den International Open Sea Swimming Championship, Mangaluru "
     "(race pages)", "source": "racepages", "name": r"\bden den\b", "date": "2027-01"},
    {"race": "brookfield-properties-powai-run/", "why": "the Powai Run, which Brookfield Properties hosts (race pages, "
     "powairun.com)", "source": "racepages", "name": r"\bpowai run\b", "date": "2027"},
]
LOG: list[str] = []


REPORT_FILES: list[Path] = []
SITEMAP_NOTE: list[str] = []


def say(line: str = "") -> None:
    LOG.append(line)
    print(line, flush=True)
    for path in REPORT_FILES:  # Dec 6, 2026: saved line by line, so a run that stops early keeps what it found
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------------------------------- the code
def git(repo: Path, *args: str, env: dict | None = None, data: bool = False):
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, timeout=600)
    if data:
        return out.returncode, out.stdout
    return out.returncode, out.stdout.decode("utf-8", "replace").strip()


def find_repo() -> Path | None:
    for base in (Path.home() / "workspace", Path.home()):
        for pattern in (".git", "*/.git", "*/*/.git", "*/*/*/.git"):   # up to 3 folders deep, like the push scripts
            for g in sorted(base.glob(pattern)) if base.exists() else []:
                rc, url = git(g.parent, "config", "--get", "remote.origin.url")
                if rc == 0 and "github.com" in url and "crawlers-repo" in url:
                    return g.parent
    return None


def fetch(repo: Path, token: str) -> str:
    env = dict(os.environ, GH_TOKEN=token, GIT_TERMINAL_PROMPT="0")
    helper = '!f() { echo username=x-access-token; echo "password=$GH_TOKEN"; }; f'
    rc, out = git(repo, "-c", "credential.helper=", "-c", f"credential.helper={helper}", "fetch", "--quiet", "--prune",
                  "origin", env=env)
    return "" if rc == 0 else re.sub(r"://[^@/]+@", "://", out)[-200:] or "git fetch failed"


def pick(repo: Path, key: str) -> str:
    """The branch with the newest version of crawler/<key>: main or fix/shared-robots (main wins a tie). A crawler on
    neither (one whose pull request is still open) comes from the branch where it was last changed."""
    worker = f"crawler/{key}/{key}_worker.py"
    best, best_t = "", -1
    for b in ("origin/main", "origin/fix/shared-robots"):
        if git(repo, "cat-file", "-e", f"{b}:{worker}")[0] == 0:
            t = int(git(repo, "log", "-1", "--format=%ct", b, "--", f"crawler/{key}")[1] or 0)
            if t > best_t:
                best, best_t = b, t
    if best:
        return best
    _, refs = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin")
    for ref in refs.splitlines():
        if ref.endswith("/HEAD") or git(repo, "cat-file", "-e", f"{ref}:{worker}")[0] != 0:
            continue
        t = int(git(repo, "log", "-1", "--format=%ct", ref, "--", f"crawler/{key}")[1] or 0)
        if t > best_t:
            best, best_t = ref, t
    return best


def find_new_india(repo: Path) -> list[str]:
    """Crawler folders on any branch that aren't on our list or the China team's, whose worker mentions India (and not
    China), so a new India crawler is checked from its first week."""
    _, refs = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin")
    found, seen = [], set(INDIA) | CHINA
    for ref in [r for r in MERGED if r in refs.splitlines()] + sorted(refs.splitlines()):
        if ref.endswith("/HEAD") or ref == "origin":
            continue
        rc, names = git(repo, "ls-tree", "--name-only", f"{ref}:crawler")
        for key in names.splitlines() if rc == 0 else []:
            if key in seen or key.startswith(("_", ".")):
                continue
            rc, text = git(repo, "show", f"{ref}:crawler/{key}/{key}_worker.py")
            if rc != 0:
                continue  # not a crawler (yet) on this branch; another branch may have it
            seen.add(key)
            if INDIA_SIGNS.search(text) and not CHINA_SIGNS.search(text):
                found.append(key)
    return sorted(found)


def unpack(repo: Path, ref: str, key: str, dest: Path) -> None:
    rc, blob = git(repo, "archive", "--format=tar", ref, f"crawler/{key}", "crawler/_shared", data=True)
    if rc != 0:
        raise RuntimeError(f"git archive failed for {ref}")
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)


# ------------------------------------------------------------------------------------------- running a crawler
def run_one(key: str, code: Path, out: Path) -> None:
    """One crawler, like a dry run but with no cap, its races saved to <out>. Runs in its own process."""
    sys.path[:0] = [str(code / "crawler" / key), str(code / "crawler" / "_shared")]
    worker = code / "crawler" / key / f"{key}_worker.py"
    result = {"source": key, "started": dt.datetime.now().isoformat(timespec="seconds"), "events": [], "error": ""}
    try:
        spec = importlib.util.spec_from_file_location(f"{key}_worker", worker)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        settings = module.load_settings(str(worker), module.SOURCE_KEY, module.SOURCE_NAME, module.ENV_PREFIX)
        settings.max_events_per_run = 100_000
        settings.max_pages = 200
        result["events"] = module.crawl(settings, lambda line: print(line, flush=True))
    except BaseException as exc:  # record it and let the other crawlers go on
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        traceback.print_exc()
    result["finished"] = dt.datetime.now().isoformat(timespec="seconds")
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def run_all(code: dict[str, Path], wdir: Path) -> None:
    procs, started = {}, time.time()
    for key, path in code.items():
        log = open(wdir / f"{key}.log", "w", encoding="utf-8")
        procs[key] = (subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--one", key, str(path),
                                        str(wdir / f"{key}.json")], stdout=log, stderr=subprocess.STDOUT,
                                       cwd=str(HERE)), log, time.time())
    waiting = set(procs)
    while waiting:
        time.sleep(15)
        for key in sorted(waiting):
            proc, log, t0 = procs[key]
            if proc.poll() is None and time.time() - t0 > MAX_MINUTES * 60:
                proc.kill()
                proc.wait()
                (wdir / f"{key}.json").write_text(json.dumps(
                    {"source": key, "events": [], "error": f"stopped: still running after {MAX_MINUTES} minutes"}),
                    encoding="utf-8")
            if proc.poll() is not None:
                log.close()
                waiting.discard(key)
                print(f"  finished {key} ({int(time.time() - started) // 60} min)", flush=True)
        if waiting and int(time.time() - started) % 120 < 15:
            print(f"  still running: {', '.join(sorted(waiting))} ({int(time.time() - started) // 60} min)",
                  flush=True)


# ------------------------------------------------------------------------------------------------- the checks
def norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def snapshot(results: dict[str, dict]) -> dict:
    snap = {"date": TODAY.isoformat(), "crawlers": {}}
    for key, data in results.items():
        races, same = {}, {}
        evs = data.get("events") or []
        for e in evs:
            sid = str(e.get("source_id") or f"{key}:{norm(e.get('name_en'))}:{e.get('start_date')}")
            race = {"name": e.get("name_en") or "", "start_date": e.get("start_date") or "",
                    "end_date": e.get("end_date") or "", "city": e.get("city") or "", "url": e.get("source_url") or ""}
            if calendar_only(e):
                race["calendar"] = True  # Dec 16, 2026: for calendar_moves() next week
            if sid in races and e.get("source_id"):
                same.setdefault(sid, [races[sid]]).append(race)
            races[sid] = race
        # Dec 7, 2026: count = listings the crawler sent, as everywhere else in the report (it was the number of
        # different ids, 741 against 742). Listings that share an id are one race on the platform: it keeps one event
        # per source_id, the last one sent (DedupService.upsert), so the others never reach it.
        snap["crawlers"][key] = {"count": len(evs), "error": data.get("error", ""), "races": races}
        if same:
            snap["crawlers"][key]["same_id"] = same
    return snap


def same_ids(snap: dict) -> list[str]:
    """Dec 7, 2026: listings of one crawler that share a source_id. The platform keeps only one race per id, so the rest
    are lost there. Found on Dec 7: Trail Running's two Casuarina AdventureX rows (Feb 6 and Nov 29, 2027) have the same
    name, year and link host, so the crawler gave them one id."""
    out = []
    for key, c in snap["crawlers"].items():
        same = c.get("same_id") or {}
        if not same:
            continue
        shown = "; ".join(f"{rows[0]['name']} ({', '.join(sorted({r['start_date'] for r in rows}))})"
                          for rows in list(same.values())[:5])
        more = f" and {len(same) - 5} more" if len(same) > 5 else ""
        out.append(f"{key}: {sum(len(r) for r in same.values())} listings share {len(same)} "
                   f"id{'s' if len(same) > 1 else ''}, so the platform keeps only one race of each: {shown}{more}")
    return out


REFUSED = re.compile(r"\bHTTP (401|403|429)\b")


def refusals(wdir: Path, keys: list[str]) -> dict[str, list[str]]:
    """Dec 7, 2026: pages each crawler skipped because the website refused it (HTTP 401, 403 or 429), from its log. On
    Dec 7 four race pages answered 403 to GitHub's servers (Go Heritage Run Hampi, India Backyard Ultra, JBG Aravalli,
    Last One Standing); nothing else in the report said why they were missing. We never work around a refusal."""
    out = {}
    for key in keys:
        path = wdir / f"{key}.log"
        if not path.exists():
            continue
        seen = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            # not a tally like "skipped {'HTTP 403': 4, ...}"
            m = next((x for x in REFUSED.finditer(line) if line[x.end():x.end() + 1] not in ("'", '"')), None)
            if not m:
                continue
            page = re.match(r"\s*Skipped\s+(.+?):\s*HTTP", line)
            item = f"{page.group(1).strip()} ({m.group(0)})" if page else " ".join(line.split())[:140]
            if item not in seen:
                seen.append(item)
        if seen:
            out[key] = seen
    return out


def previous_snapshot(wdir: Path) -> dict | None:
    for d in sorted(WEEKS.iterdir(), reverse=True) if WEEKS.exists() else []:
        if d != wdir and d.name < wdir.name and (d / "snapshot.json").exists():
            return json.loads((d / "snapshot.json").read_text(encoding="utf-8"))
    return None


def ago(prev: dict | None) -> str:
    """'last week' when the run this one is compared with was 5 to 9 days ago; otherwise its date ('on Dec 3'), so a
    shorter or longer gap is never called last week (Dec 7, 2026)."""
    try:
        d = dt.date.fromisoformat(str((prev or {}).get("date", "")))
    except ValueError:
        return "last time"
    return "last week" if 5 <= (TODAY - d).days <= 9 else f"on {d:%b} {d.day}"


def then(value, prev: dict | None) -> str:
    """'last week 249', or '249 on Dec 3' when the previous run wasn't a week ago."""
    when = ago(prev)
    return f"last week {value}" if when == "last week" else f"{value} {when}"


def alerts(snap: dict, prev: dict | None) -> list[str]:
    out = []
    for key, c in snap["crawlers"].items():
        before = ((prev or {}).get("crawlers") or {}).get(key, {}).get("count")
        if c["error"]:
            out.append(f"{key}: FAILED: {c['error'][:160]}")
        elif c["count"] == 0:
            out.append(f"{key}: found no races" + (f" ({then(before, prev)})" if before is not None else ""))
        elif before and before >= 6 and c["count"] <= before / 2:
            out.append(f"{key}: {c['count']} races, down from {before} {ago(prev)}")
    return out


def lost_upcoming(snap: dict, prev: dict | None, least: int = 10, share: float = 0.10) -> list[str]:
    """Dec 17, 2026: a crawler that still runs but lost races that haven't happened yet: at least <least> of them and
    at least <share> of what it had. Races that happen drop off every week; races still to come shouldn't. MarathonMitra
    went from 226 to 186 between Dec 8 and Dec 14 (its sitemap had begun to list only the newest 100 pages), which the
    half-as-many alert didn't catch. Rides known only from a calendar are left out: calendar_moves names those."""
    out = []
    if not prev:
        return out
    today = TODAY.isoformat()
    for key, c in snap["crawlers"].items():
        before = ((prev.get("crawlers") or {}).get(key) or {}).get("races") or {}
        if c["error"] or not c["races"] or not before:
            continue  # a failed or empty run is already an alert
        if c["count"] <= len(before) / 2 and len(before) >= 6:
            continue  # already named by the half-as-many alert
        gone = sorted((p["start_date"], p["name"]) for sid, p in before.items()
                      if sid not in c["races"] and p["start_date"] >= today and not p.get("calendar"))
        if len(gone) >= least and len(gone) >= share * len(before):
            sample = ", ".join(f"{n} ({d})" for d, n in gone[:3])
            out.append(f"{key}: {len(gone)} of its {len(before)} races {ago(prev)} that haven't happened yet are gone "
                       f"({c['count']} now), e.g. {sample}")
    return out

def changes(snap: dict, prev: dict | None) -> tuple[list[str], list[str], list[str]]:
    moved, gone, new = [], [], []
    if not prev:
        return moved, gone, new
    today = TODAY.isoformat()
    for key, c in snap["crawlers"].items():
        before = ((prev.get("crawlers") or {}).get(key) or {}).get("races") or {}
        if c["error"] or not c["races"]:
            continue  # a failed run is an alert, not 50 disappeared races
        for sid, r in c["races"].items():
            p = before.get(sid)
            if p is None:
                new.append(f"{r['name']} ({key}, {r['start_date']}, {r['city']})")
                continue
            if p["start_date"] != r["start_date"]:
                moved.append(f"date: {r['name']} ({key}): {p['start_date']} -> {r['start_date']}  {r['url']}")
            if norm(p["city"]) != norm(r["city"]):
                moved.append(f"city: {r['name']} ({key}): {p['city']} -> {r['city']}  {r['url']}")
        for sid, p in before.items():
            if sid not in c["races"] and p["start_date"] >= today:
                gone.append(f"{p['name']} ({key}, {p['start_date']}, {p['city']})  {p['url']}")
    return moved, gone, new


def calendar_moves(snap: dict, prev: dict | None) -> list[str]:
    """Dec 16, 2026: a ride known only from a calendar (Audax India) whose id changed since last week: one with the same
    name (club, distance and kind) and city is gone and a new one is there. That happens when AIR moves it to another
    month (or a month gains or loses a second ride of that distance). The platform keeps the race under the old id as
    well, so that draft is a duplicate to delete there by hand. The crawler can't keep the id: it remembers nothing
    between runs."""
    out = []
    if not prev:
        return out
    today = TODAY.isoformat()
    for key, c in snap["crawlers"].items():
        before = ((prev.get("crawlers") or {}).get(key) or {}).get("races") or {}
        if c["error"] or not c["races"]:
            continue
        gone, new = {}, {}
        for sid, p in before.items():
            if p.get("calendar") and sid not in c["races"] and p["start_date"] >= today:
                gone.setdefault((norm(p["name"]), norm(p["city"])), []).append((p["start_date"], sid, p))
        for sid, r in c["races"].items():
            if r.get("calendar") and sid not in before:
                new.setdefault((norm(r["name"]), norm(r["city"])), []).append((r["start_date"], sid, r))
        for k in sorted(gone.keys() & new.keys()):
            for (d0, sid0, p), (d1, _, _) in zip(sorted(gone[k]), sorted(new[k])):
                out.append(f"{p['name']} ({key}, {p['city']}): {d0} -> {d1}; delete the old draft {sid0}")
    return out


def duplicates(events: list[dict], cc) -> tuple[list[list[dict]], list[str], list[str]]:
    races = [e for e in events if not cc.NOT_A_RACE.search(e.get("name_en") or "")]
    groups = cc.unique_groups(races)
    across, within = [], []
    for g in groups:
        sources = [e["_source"] for e in g]
        line = " | ".join(sorted({f"{e.get('name_en')} ({e['_source']}, {e.get('city')})" for e in g}))
        if len(set(sources)) > 1:
            across.append(f"{g[0].get('start_date')}: {line}")
        if len(sources) > len(set(sources)):
            within.append(f"{g[0].get('start_date')}: {line}")
    return groups, across, within


def get_sitemap(wdir: Path, groups: list[list[dict]], cc) -> str:
    """Saves RacesIndia's sitemap (its robots.txt allows it) and this week's races for coverage.py. '' if fine."""
    cc.OUT = wdir
    status = cc.fetch_sitemap()
    if not (wdir / "racesindia_sitemap.xml").exists():
        # Dec 6, 2026: if RacesIndia can't be read today (its bot protection may block some servers), count on our
        # saved copy of the fixed benchmark list instead, so its number is still there; the report says so.
        older = sorted((m for m in WEEKS.glob("*/racesindia_sitemap.xml") if m.parent != wdir), reverse=True)
        if older:  # the list as RacesIndia last gave it to us
            (wdir / "racesindia_sitemap.xml").write_text(older[0].read_text(encoding="utf-8"), encoding="utf-8")
            SITEMAP_NOTE.append(f"RacesIndia couldn't be read today ({str(status)[:80]}), so coverage is counted on its "
                                f"list as saved on {older[0].parent.name}.")
            return _unique_events(wdir, groups)
        saved = HERE / "baseline_301.txt"
        if not saved.exists():
            return f"RacesIndia's sitemap couldn't be read ({status})"
        slugs = [x.strip() for x in saved.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]
        (wdir / "racesindia_sitemap.xml").write_text(
            "<urlset>" + "".join(f"<url><loc>https://www.racesindia.com/races/{x}</loc></url>" for x in slugs)
            + "</urlset>", encoding="utf-8")
        SITEMAP_NOTE.append(f"RacesIndia couldn't be read today ({str(status)[:80]}), so both coverage numbers are "
                            f"counted on our saved copy of the benchmark list ({len(slugs)} races).")
    return _unique_events(wdir, groups)


def _unique_events(wdir: Path, groups: list[list[dict]]) -> str:
    (wdir / "unique_events.json").write_text(json.dumps(
        [{"name": g[0].get("name_en"), "start_date": g[0].get("start_date"), "city": g[0].get("city"),
          "sources": sorted({e["_source"] for e in g}), "names": sorted({e.get("name_en") or "" for e in g}),
          "cities": sorted({e.get("city") or "" for e in g} - {""}),
          "organizers": sorted({e.get("organizer_name") or "" for e in g} - {""})} for g in groups],
        ensure_ascii=False, indent=1), encoding="utf-8")
    return ""


def covered_ledger(base: dict, prev: dict | None) -> tuple[dict, int | None]:
    """Dec 7, 2026 : a race on the benchmark list counts once we've had it. It stays counted after it happens, and when
    its page refuses GitHub's servers, drops its date or stops matching. Only races out on purpose come off (CANT: their
    terms ban crawling; WRONG; NOT_INDIA). Returns the ledger (address -> what we know) and last week's count, counted
    the same way."""
    pb = (prev or {}).get("baseline") or {}
    had = {k: dict(v) for k, v in (pb.get("covered") or {}).items()}
    if not had:  # first week with the ledger: last week's races plus covered_before.txt (counted Dec 3-5)
        for slug, d in (pb.get("dates") or {}).items():
            had[slug] = {"since": (prev or {}).get("date", ""), "last": (prev or {}).get("date", ""), "date": d}
        seed = HERE / "covered_before.txt"
        if seed.exists():
            for line in seed.read_text(encoding="utf-8").splitlines():
                if line.strip() and not line.startswith("#"):
                    slug, _, why = line.partition("|")
                    had.setdefault(slug.strip().strip("/"), {"since": "2026-12-03", "why": why.strip()})
    out = lambda s: (any(re.search(p, s.split("/")[0]) for p, _ in CANT) or s.split("/")[0] in WRONG  # noqa: E731
                     or any(re.search(p, s) for p in NOT_INDIA))
    last = len([s for s in had if not out(s)]) if had else None
    for slug, d in (base.get("dates") or {}).items():
        info = had.get(slug, {})
        had[slug] = {"since": info.get("since") or TODAY.isoformat(), "last": TODAY.isoformat(), "date": d}
    return {s: v for s, v in sorted(had.items()) if not out(s)}, last


def coverage(wdir: Path, events: list[dict], as_of: dt.date | None = None, only: list[str] | None = None,
             name: str = "coverage.txt", watch: set | None = None, known: dict | None = None) -> dict:
    """RacesIndia's list against this week's races, counted by coverage.py as on <as_of>, plus the hand-checked
    matches. With <only>, just those races count (the fixed benchmark list, 300 since one turned out to be in Nepal); one
    RacesIndia has since removed counts as missing. Races held outside India (NOT_INDIA) never count.
    watch/known (Dec 7, 2026): RacesIndia's year-only addresses to keep counting after Jan 1, and the races we had in
    earlier weeks (see coverage.py)."""
    import coverage as cv
    cv.OUT, cv.TODAY = wdir, as_of or TODAY
    cv.WATCH, cv.KNOWN = set(watch or ()), dict(known or {})
    with contextlib.redirect_stdout(io.StringIO()):
        cv.main()
    learned = dict(getattr(cv, "LEARNED", {}))
    (wdir / "coverage.txt").replace(wdir / name)
    text = (wdir / name).read_text(encoding="utf-8")
    total = int(re.search(r"from .*? on\): (\d+)", text).group(1))
    def block(title: str) -> list[str]:
        if f"== {title}" not in text:
            return []  # coverage.py leaves out an empty section (nothing matched, e.g. every crawler failed that week)
        rest = text.split(f"== {title}", 1)[1].split("\n", 1)
        return [x.strip() for x in (rest[1] if len(rest) > 1 else "").split("\n==", 1)[0].splitlines() if x.strip()]
    missing = block("Not on our list")
    matched = block("Matched")
    if only is not None:
        keep = set(only)
        seen = set(missing) | {m.split("  ->  ")[0] for m in matched}
        matched = [m for m in matched if m.split("  ->  ")[0] in keep]
        missing = [m for m in missing if m in keep] + sorted(keep - seen)
        total = len(keep)
    abroad = [m for m in missing if any(re.search(p, m) for p in NOT_INDIA)]
    missing = [m for m in missing if m not in abroad]
    total -= len(abroad)  # not Indian races: they don't count either way
    wrong = [m for m in matched if m.split("/")[0] in WRONG]
    today = TODAY.isoformat()
    hand, hand_lost = [], []
    for rule in HAND:
        race = next((m for m in missing if m.startswith(rule["race"]) or m + "/" == rule["race"]), "")
        if not race:
            continue  # not on RacesIndia's list this week, or matched automatically
        hit = next((e for e in events if (not rule.get("source") or e["_source"] == rule["source"])
                    and re.search(rule.get("name", ""), e.get("name_en") or "", re.I)
                    and re.search(rule.get("city", ""), e.get("city") or "", re.I)
                    and re.search(rule.get("text", ""), " ".join(str(e.get(k) or "") for k in
                                                                 ("name_en", "city", "raw_detail_text")), re.I)
                    and (e.get("start_date") or "").startswith(rule.get("date", ""))
                    and (e.get("start_date") or "") >= today), None)
        if hit:
            hand.append(f"{race}  ->  {hit.get('name_en')} | {hit.get('start_date')} | {rule['why']}")
        else:
            hand_lost.append(f"{race}: {rule['why']}, not found this week")
    hand_races = {h.split("  ->  ")[0] for h in hand}
    still = [m for m in missing if m not in hand_races] + [w.split("  ->  ")[0] for w in wrong]
    count = len(matched) - len(wrong) + len(hand)
    dates = {}  # Dec 7, 2026: each race we have -> our date, so next week can name a race we lose
    for m in [x for x in matched if x not in wrong] + hand:
        address, _, rest = m.partition("  ->  ")
        parts = rest.split(" | ")
        dates[address.strip().strip("/")] = parts[1].strip()[:10] if len(parts) > 1 else ""
    return {"total": total, "automatic": len(matched) - len(wrong), "hand": hand, "hand_lost": hand_lost,
            "wrong": wrong, "count": count, "missing": still, "dates": dates, "learned": learned}


def recheck(missing: list[str], key: str, wdir: Path) -> tuple[list[str], int]:
    """Searches again for each race still missing; lists pages that show its date next to its name."""
    import recheck_2027 as rc
    m1, m2 = rc.m1, rc.m2
    known = {}
    old = HERE / "out" / "missing_races2.csv"
    if old.exists():
        import csv
        for r in csv.DictReader(old.open(encoding="utf-8")):
            if r.get("url") and r.get("status") in ("date found", "several dates"):
                known[r["race"]] = r["url"]
    lines, searches = [], 0
    for n, race in enumerate(missing, 1):
        print(f"  [{n}/{len(missing)}] {race}", flush=True)
        _, year = m1.query_for(race)
        hint = m2.month_hint(race)
        found, seen = [], set()
        if race in known:
            info = rc.look(known[race], race, year)
            seen.add(rc.norm_url(known[race]))
            if info["status"] == "read" and info["all_words"] and info["near"]:
                found.append(info)
        words = " ".join(w for w in race.split("/")[0].split("-") if not re.fullmatch(r"\d+(st|nd|rd|th)?", w))
        month = m1.MONTHS[hint - 1] if hint else "date"
        results = []
        for q in [f"{words} {year}", f"{words} {month} {year} registration",
                  f"{words} {year} race date venue"][:SEARCHES_PER_RACE]:
            try:
                results += m1.search("tavily", key, q)
                searches += 1
            except Exception as exc:
                lines.append(f"{race}: search failed ({str(exc)[:60]})")
        read = 0
        for res in results:
            u = res.get("url", "")
            if not u.startswith("http") or rc.norm_url(u) in seen or rc.skipped_site(urlparse(u).netloc):
                continue
            seen.add(rc.norm_url(u))
            if read >= PAGES_PER_RACE:
                break
            read += 1
            info = rc.look(u, race, year)
            if info["status"] == "read" and info["all_words"] and info["near"]:
                found.append(info)
        for info in found[:3]:
            lines.append(f"{race}" + (f" (RacesIndia's month: {m1.MONTHS[hint - 1].title()})" if hint else ""))
            lines += rc.describe(info, hint)
            try:  # Dec 6, 2026: what the website's terms say, before Claude adds anything from it
                import terms_scan
                lines.append("     " + terms_scan.check(info["url"], m2.fetch, rc.robots_ok))
            except Exception as exc:
                lines.append(f"     terms: couldn't check ({type(exc).__name__})")
    (wdir / "candidates.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines, searches


class RobotsCache:
    """robots.txt read once per website and applied to each page's own address (RFC 9309: a 4xx answer means no
    rules; an unreachable file means nothing may be fetched)."""

    def __init__(self):
        from event_worker_common import HttpClient, Settings
        self.settings = Settings(source_key="weeklycheck", source_name="Weekly check", env_prefix="WEEKLY",
                                 timeout=20, retry_limit=1)
        self.http, self.rules = HttpClient(self.settings), {}

    def allowed(self, url: str) -> bool:
        from event_worker_common import robots_rules_allow
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self.rules:
            try:
                status, text, _ = self.http.request(base + "/robots.txt")
                self.rules[base] = "" if 400 <= status < 500 else (text if 200 <= status < 300 else None)
            except Exception:
                self.rules[base] = None
        rules = self.rules[base]
        if rules is None:
            return False
        return robots_rules_allow(rules, self.settings.user_agent, url) if rules else True


def calendar_only(e: dict) -> bool:
    """A ride sent from a calendar listing alone, with no page of its own yet (Audax India, Dec 16, 2026)."""
    return "calendar-only" in (e.get("tags") or [])


def page_accuracy(events: list[dict], wdir: Path) -> list[str]:
    """accuracy_check.py from Dec 1 on every listing instead of a sample: its own page read again for our date, city
    and distances, and races two of our websites date differently. Its reader kept robots.txt's answer for a
    website's first page; here each page's own address is checked."""
    import random
    import accuracy_check as ac
    robots = RobotsCache()

    def get(self, url: str):
        host = urlparse(url).netloc
        if not host:
            return None, "bad address"
        if not robots.allowed(url):
            return None, "robots.txt doesn't allow it"
        wait = 2.0 - (time.time() - self.last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.time()
        try:
            status, body, _ = self.http.request(url)
        except Exception as exc:
            return None, f"couldn't open ({str(exc)[:60]})"
        return (body, "") if status == 200 else (None, f"HTTP {status}")

    ac.Fetcher.get = get
    # official_url left out here: the organizer check below reads organizer sites more thoroughly
    # _official: read only when the listing page shows another date (our crawlers take the organizer's date then)
    # Rides known only from a calendar are left out: their page is the whole calendar grid ("28 - 400"), which no date
    # check can read, and hundreds of them share that one page (it would be read once per ride).
    rows = [dict(e, official_url="", _official=e.get("official_url") or "") for e in events
            if e.get("source_url") and e.get("start_date") and not calendar_only(e)]
    left_out = sum(1 for e in events if calendar_only(e))
    random.Random(7).shuffle(rows)  # mixes the websites, so the 2-second wait per website rarely holds anything up
    ac.REPORT.clear()
    for step in (lambda: ac.part_a_b(rows), lambda: ac.part_c(events)):
        try:
            step()
        except Exception as exc:
            ac.REPORT.append(f"[failed: {type(exc).__name__}: {str(exc)[:200]}]")
    lines = [x.replace(" random races)", " races: every listing)") for x in ac.REPORT]
    if left_out:  # first, so the weekly report (which shows the first 150 lines) always has it
        lines.insert(0, f"Not re-read: {left_out} rides known only from a club calendar (no page of their own yet)")
    (wdir / "accuracy.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def organizer_check(events: list[dict], wdir: Path) -> list[str]:
    import organizer_check as oc
    oc.OUT = wdir
    oc.bt.load_results = lambda: ([], events)
    with contextlib.redirect_stdout(io.StringIO()):
        oc.main()
    return (wdir / "organizer_check.txt").read_text(encoding="utf-8").splitlines()


TYPE_WORDS = {"half_marathon": "half marathons", "marathon": "marathons", "ultra": "ultras", "trail": "trail races",
              "triathlon": "triathlons", "cycling": "cycling", "other": "other (swims, obstacle races, walks and more)"}


def _pair(lines: list[str], pattern: str) -> tuple[int, int] | None:
    for line in lines:
        m = re.search(pattern, line)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def sales_summary(events: list[dict], groups: list[list[dict]], snap: dict, base: dict | None,
                   last_base: dict | None, new: list[str], moved: list[str], acc: list[str], org: list[str],
                   first_week: bool = False, when: str = "last week") -> list[str]:
    """The week's numbers in plain words for sales to forward: no crawler names, no internal files."""
    n = lambda x: f"{x:,}"  # noqa: E731
    pct = lambda a, b: f"{100 * a / b:.1f}%" if b else "-"  # noqa: E731
    sites = sum(1 for c in snap["crawlers"].values() if c["count"])
    if not events:
        return [f"INDIA RACE DATA: WEEKLY SUMMARY, {TODAY:%a %b} {TODAY.day}, {TODAY.year}", "",
                "No numbers this week: the check couldn't collect any races (see the ALERTS in the weekly report).",
                "Don't forward this; send Claude the weekly report instead."]
    out = [f"INDIA RACE DATA: WEEKLY SUMMARY, {TODAY:%a %b} {TODAY.day}, {TODAY.year}", "", "Races",
           f"- {n(len(groups))} different upcoming endurance races in India this week, from {sites} sources "
           f"({n(len(events))} listings before duplicates are removed)."]
    # Dec 16, 2026: rides known only from a ride calendar (tag calendar-only) count as races, and the summary says what
    # they are, without naming the source (this goes to clients)
    cal = [e for e in events if calendar_only(e)]
    if cal:
        proposed = sum(1 for e in cal if "proposed-calendar" in (e.get("tags") or []))
        out.append(f"- {n(len(cal))} of the listings are long-distance cycling rides (brevets) announced on a ride "
                   f"calendar with their date, distance, club and city, but with no page of their own yet"
                   + (f"; {n(proposed)} of them are on a proposed calendar whose dates may still change." if proposed
                      else "."))
    types = collections.Counter(e.get("event_type") or "other" for e in events)
    if types:
        out.append("- By type (listings): " + ", ".join(f"{TYPE_WORDS.get(t, t)} {n(c)}" for t, c in types.most_common()) + ".")
    since = when if when in ("last week", "last time") else when.removeprefix("on ")  # Dec 7, 2026: "Since Dec 3"
    out.append("- No comparison with last week this time (the check moved to a new setup); from next week this line "
               "shows what changed." if first_week else
               f"- Since {since}: {n(len(new))} new listings and {n(len(moved))} date or city updates.")
    if base:
        was = ("" if not last_base else f"; last week {last_base['count']}" if when == "last week"
               else f"; {last_base['count']} {when}")
        out += ["", "Coverage",
                f"- {base['count']} of the {base['total']} races on RacesIndia's public race calendar of Nov 30, 2026 "
                f"({pct(base['count'], base['total'])})" + was + ".",
                "  That list is kept fixed as our benchmark. A race counts once we have collected it, also after it "
                "has taken place."]
    out += ["", "Accuracy (checked automatically every week)"]
    d, c, k = (_pair(acc, r"Date on the page matches ours:\s*(\d+)/(\d+)"),
               _pair(acc, r"City on the page matches ours:\s*(\d+)/(\d+)"),
               _pair(acc, r"Our distances found on the page:\s*(\d+)/(\d+)"))
    if d and d[1]:
        parts = [f"dates match on {n(d[0])} of {n(d[1])}"] + ([f"cities on {n(c[0])} of {n(c[1])}"] if c and c[1] else []) \
            + ([f"distances on {n(k[0])} of {n(k[1])}"] if k and k[1] else [])
        note = ""
        for line in acc:
            m = re.search(r"so not checked: (\d+)", line)
            if m and int(m.group(1)):
                note = f" ({m.group(1)} listings whose page needs a browser to show its date weren't checked)"
        out.append("- Against each race's own web page: " + ", ".join(parts) + "." + note)
    else:
        out.append("- Against each race's own web page: not checked this week.")
    od, oc_, ok = (_pair(org, r"^\s*Dates:\s*(\d+)/(\d+)"), _pair(org, r"^\s*Cities:\s*(\d+)/(\d+)"),
                   _pair(org, r"^\s*Distances:\s*(\d+)/(\d+)"))
    if od and od[1]:
        parts = [f"dates {n(od[0])} of {n(od[1])}"] + ([f"cities {n(oc_[0])} of {n(oc_[1])}"] if oc_ and oc_[1] else []) \
            + ([f"distances {n(ok[0])} of {n(ok[1])}"] if ok and ok[1] else [])
        out.append("- Against the organizers' own websites, where they show it: " + ", ".join(parts) + ".")
    out.append("- Anything that doesn't match is checked by hand. Up to now those have been formatting differences "
               "(such as distances written without \"km\") or errors on the source website.")
    paged = [e for e in events if not calendar_only(e)]  # the shares below: listings with a page of their own
    has = lambda f: sum(1 for e in paged if e.get(f) not in (None, "", []))  # noqa: E731
    if events:
        out += ["", "What each race includes",
                "- Name, dates, city, race type and a link to the race's page on every race"
                + (" (for the brevets above, a link to the calendar that lists them)." if cal else "."),
                f"- Distances on {pct(has('distance'), len(paged))}, organizer on {pct(has('organizer_name'), len(paged))}, "
                f"price on {pct(has('price_min'), len(paged))}, registration status on "
                f"{pct(has('registration_status'), len(paged))}, the state on {pct(has('province'), len(paged))} and "
                f"a separate registration link on {pct(has('registration_url'), len(paged))} of listings"
                + (" with a page of their own." if cal else "."),
                "- The state and the registration link are filled only when the race's source states them."]
    return out


# ---------------------------------------------------------------------------------------------------- main
def main() -> int:
    if sys.argv[1:2] == ["--one"]:
        run_one(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        return 0
    sys.path.insert(0, str(HERE))
    sys.path.insert(1, str(HERE / "crawler" / "_shared"))
    try:
        import count_events as cc
    except ImportError as exc:
        print(f"STOPPED: {exc}. Run this from Event_Count (next to count_events.py and coverage.py).")
        return 1
    repo = find_repo()
    if not repo:
        print("STOPPED: couldn't find your copy of crawlers-repo on Replit. Send Claude this message.")
        return 1
    wdir = WEEKS / TODAY.isoformat()
    wdir.mkdir(parents=True, exist_ok=True)
    # Dec 6, 2026: setup.sh hands the token over in GH_TOKEN; it's taken out of the environment at once, so no
    # crawler ever sees it
    token = os.environ.pop("GH_TOKEN", "").strip() or getpass.getpass(
        "Paste your GitHub token to get the newest code (hidden), or press Enter to use the code already downloaded: "
    ).strip()
    problem = fetch(repo, token) if token else "no token: using the code already downloaded"
    problem_fetch = problem
    del token
    if "TAVILY_API_KEY" in os.environ:  # set by setup.sh (empty = skip the search); taken out at once, like the token
        tavily = os.environ.pop("TAVILY_API_KEY").strip()
    else:
        tavily = getpass.getpass(
            "Paste your Tavily key for the new-race search (hidden), or press Enter to skip that part: ").strip()

    code_root = Path(tempfile.mkdtemp(prefix="weekly-code-"))
    code, picks = {}, {}
    found = find_new_india(repo)
    keys = INDIA + found
    for key in keys:
        ref = pick(repo, key)
        if not ref:
            picks[key] = "not on GitHub"
            continue
        unpack(repo, ref, key, code_root / key)
        code[key] = code_root / key
        picks[key] = f"{ref.replace('origin/', '')} @ {git(repo, 'log', '-1', '--format=%h %cs', ref, '--', f'crawler/{key}')[1]}" \
            + ("" if ref in MERGED else " (not merged yet)")
    print(f"Running {len(code)} crawlers side by side (30-45 minutes), then the checks. Leave this tab open.",
          flush=True)
    run_all(code, wdir)

    results = {}
    for key in keys:
        p = wdir / f"{key}.json"
        results[key] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else \
            {"events": [], "error": picks.get(key, "no output")}
    events = []
    for key, data in results.items():
        for e in data.get("events") or []:
            e["_source"] = key
            events.append(e)
    snap = snapshot(results)
    prev = previous_snapshot(wdir)
    # Dec 7, 2026: a crawler that isn't merged (only on its own branch) is run and shown in the alerts and the table,
    # but left out of every number after them: changes, duplicates, coverage, accuracy, the sample and the sales summary.
    # Our data is what's merged. (On Dec 7 an Oct 30 branch's "trailrunningindia" added 40 listings to the totals.)
    unmerged = sorted(k for k, p in picks.items() if "(not merged yet)" in p)
    snap["unmerged"] = unmerged
    snap_m = dict(snap, crawlers={k: v for k, v in snap["crawlers"].items() if k not in unmerged})
    (wdir / "snapshot.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    # Dec 7, 2026: what goes in the verdict at the top of the report. "attention" marks the run as failed on GitHub
    # Actions, so GitHub emails Mark; notes are just listed.
    attention, notes = [], []
    since = ago(prev).removeprefix("on ") if prev else "last week"
    try:
        import weekly_more as wm
    except Exception as exc:
        wm = None
        notes.append(f"The extra checks couldn't load ({type(exc).__name__}: {str(exc)[:80]})")

    FOR_CLAUDE.mkdir(parents=True, exist_ok=True)
    for path in (wdir / "report.txt", FOR_CLAUDE / f"weekly-report-{TODAY.isoformat()}.txt"):
        path.write_text("", encoding="utf-8")
        REPORT_FILES.append(path)
    say(f"WEEKLY CHECK {TODAY.isoformat()}" + (f", compared with {prev['date']}" if prev else ", first run (next week's "
                                                                                          "report compares with this one)"))
    if problem:
        say(f"  Note: {problem}")
    say("")
    al = alerts(snap, prev) + lost_upcoming(snap, prev) + same_ids(snap)
    attention += [f"Crawler {a}" for a in al if a.split(":")[0] not in unmerged]
    notes += [f"Crawler {a} (not merged yet)" for a in al if a.split(":")[0] in unmerged]
    say(f"== ALERTS ({len(al)}) ==")
    for line in al or ["none"]:
        say(f"  {line}")
    say("")
    say("== RACES PER CRAWLER ==")
    if found:
        say(f"  New India crawler{'s' if len(found) > 1 else ''} found on GitHub and run too: {', '.join(found)}")
    for key in keys:
        c = snap["crawlers"][key]
        before = ((prev or {}).get("crawlers") or {}).get(key, {}).get("count")
        diff = f" ({then(before, prev)})" if before is not None and before != c["count"] else ""
        evs = results[key].get("events") or []
        sent = (f"   state {sum(1 for e in evs if e.get('province'))}, link "
                f"{sum(1 for e in evs if e.get('registration_url'))}") if evs else ""
        say(f"  {key:<15}{c['count']:>5}{diff}{sent}   code: {picks.get(key, '-')}")
    say(f"  {'total':<15}{sum(c['count'] for c in snap['crawlers'].values()):>5}")
    if unmerged:
        say(f"  Not merged yet, so left out of every number below: {', '.join(unmerged)} "
            f"({sum(snap['crawlers'][k]['count'] for k in unmerged)} listings)")
        notes.append(f"Left out of the numbers because not merged yet: {', '.join(unmerged)}")
    if found:
        notes.append(f"New India crawler{'s' if len(found) > 1 else ''} found on GitHub and run too: {', '.join(found)}")
    try:  # Dec 7, 2026: pages that refused us, from the crawlers' logs
        refused = refusals(wdir, keys)
        snap["refused"] = refused
        before_r = (prev or {}).get("refused")
        say("")
        say("== PAGES THAT REFUSED US (HTTP 401, 403 or 429, from the crawlers' logs; we never work around a refusal: "
            "ask the website, or take the race from another source that allows it) ==")
        for key, items in refused.items():
            fresh = [i for i in items if before_r is not None and i not in before_r.get(key, [])]
            say(f"  {key}: {len(items)}{' (not merged yet)' if key in unmerged else ''}: {', '.join(items[:12])}"
                + (f" and {len(items) - 12} more" if len(items) > 12 else "")
                + (f"; new since {since}: {', '.join(fresh)}" if fresh else ""))
            notes.append(
                f"{key}: {len(items)} page{'s' if len(items) > 1 else ''} refused us"
                + (" (not merged yet)" if key in unmerged else "") + f": {', '.join(items[:6])}"
                + (f" and {len(items) - 6} more" if len(items) > 6 else ""))
        if not refused:
            say("  none")
    except Exception as exc:
        say(f"== PAGES THAT REFUSED US: couldn't read the logs ({type(exc).__name__}: {str(exc)[:100]}) ==")
    if wm:
        try:  # Dec 7, 2026: what changed in the code, to explain a change in the numbers
            start = (prev or {}).get("date") or (TODAY - dt.timedelta(days=7)).isoformat()
            lines = wm.code_changes(git, repo, start)
            say("")
            say(f"== CODE CHANGES IN THE CRAWLERS SINCE {start} (crawlers-repo) ==")
            for line in lines or ["none"]:
                say(f"  {line}")
        except Exception as exc:
            say(f"== CODE CHANGES: couldn't read them ({type(exc).__name__}: {str(exc)[:100]}) ==")

    moved, gone, new = changes(snap_m, prev)
    cal_moves = calendar_moves(snap_m, prev)
    if cal_moves:
        notes.append(f"{len(cal_moves)} calendar-only ride{'s' if len(cal_moves) > 1 else ''} got a new id; the old "
                     "draft stays on the platform (see CALENDAR RIDES WITH A NEW ID)")
    (wdir / "changes.txt").write_text("\n".join(["== Date or city changed =="] + moved + ["", "== Gone =="] + gone
                                                + ["", "== New =="] + new + ["", "== Calendar rides with a new id "
                                                                             "(old draft to delete) =="] + cal_moves)
                                     + "\n", encoding="utf-8")
    say("")
    say(f"== CHANGED SINCE LAST WEEK: {len(moved)} date or city changes, {len(gone)} gone while still upcoming, "
        f"{len(new)} new ==")
    for line in moved[:40]:
        say(f"  {line}")
    for line in gone[:25]:
        say(f"  gone: {line}")
    if len(moved) > 40 or len(gone) > 25:
        say("  (the rest are in changes.txt)")
    if cal_moves:
        say("")
        say(f"== CALENDAR RIDES WITH A NEW ID: {len(cal_moves)}; the race under the old id stays on the platform as a "
            "duplicate, so delete that draft there ==")
        for line in cal_moves[:40]:
            say(f"  {line}")

    events = [e for e in events if e["_source"] not in unmerged]  # Dec 7, 2026: merged crawlers only from here on
    groups, across, within = duplicates(events, cc)
    (wdir / "duplicates.txt").write_text("\n".join([f"== Same race from two or more crawlers ({len(across)}) =="]
                                                   + across + ["", f"== Same race twice from one crawler "
                                                                   f"({len(within)}) =="] + within) + "\n",
                                         encoding="utf-8")
    say("")
    say(f"== DUPLICATES: {len(events)} races found, {len(groups)} different; {len(across)} come from two or more "
        f"crawlers (normal, listed in duplicates.txt); {len(within)} appear twice in one crawler ==")
    for line in within[:30]:
        say(f"  {line}")
    snap["unique"] = len(groups)
    if wm:
        try:  # Dec 7, 2026: a field a crawler stops filling means its website changed; nothing else catches that
            # Rides known only from a calendar (tag calendar-only) carry no price or registration by design: left out
            # here, so they don't read as a website that stopped showing those fields.
            fields = wm.field_counts({k: dict(v, events=[e for e in v.get("events") or [] if not calendar_only(e)])
                                      for k, v in results.items() if k not in unmerged})
            snap["fields"] = fields
            drops, table = wm.field_changes(fields, (prev or {}).get("fields"), since)
            attention += drops
            say("")
            say(f"== WHAT EACH CRAWLER'S RACES CARRY: share of its races with each field (changes of 10 points or more "
                f"since {since} in brackets) ==")
            for line in table:
                say(f"  {line}")
        except Exception as exc:
            say(f"== FIELDS: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")
        try:
            bad, lines = wm.platform_check(events)
            before = (prev or {}).get("platform") or {}
            snap["platform"] = bad
            per: dict[str, dict] = {}  # one line per crawler; new or growing: attention, the same as before: a note
            for k, n in sorted(bad.items()):
                key, err = k.split("|", 1)
                g = per.setdefault(key, {"n": 0, "why": [], "new": False})
                g["n"], g["new"] = max(g["n"], n), g["new"] or n > before.get(k, 0)
                g["why"].append(err)
            for key, g in per.items():
                (attention if g["new"] else notes).append(
                    f"{key}: {g['n']} listing{'s' if g['n'] > 1 else ''} the platform would turn away "
                    f"({', '.join(g['why'])})")
            say("")
            say("== PLATFORM CHECK: every listing through the crawlers' own validate_event (what the platform turns away) ==")
            for line in lines:
                say(f"  {line}")
        except Exception as exc:
            say(f"== PLATFORM CHECK: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")

    say("")
    base = last_b = None
    acc_lines, org_lines = [], []
    problem = get_sitemap(wdir, groups, cc)
    for note in SITEMAP_NOTE:
        say(f"  Note: {note}")
        say("")
    baseline_file = HERE / "baseline_301.txt"
    if not problem and baseline_file.exists():
        only = [x.strip() for x in baseline_file.read_text(encoding="utf-8").splitlines()
                if x.strip() and not x.startswith("#")]
        try:  # Dec 6, 2026: a failure here no longer stops the rest of the check
            base = coverage(wdir, events, dt.date(2026, 11, 30), only, "coverage_baseline.txt")
        except Exception as exc:
            base = None
            say(f"== COVERAGE ON THE BENCHMARK LIST: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")
        last_b = (prev or {}).get("baseline")
    if base:
        ledger = {}
        try:  # Dec 7, 2026 : once we've had a race on the list it stays counted
            ledger, last_cum = covered_ledger(base, prev)
            base["now"] = base["count"]
            base["kept"] = [s for s in ledger if s not in (base.get("dates") or {})]
            base["count"] = len(ledger)
            base["missing"] = [m for m in base["missing"] if m.strip().strip("/") not in ledger]
            if last_b and last_cum is not None:
                last_b = dict(last_b, count=last_cum)
        except Exception as exc:
            say(f"  Note: couldn't add the races we had earlier ({type(exc).__name__}: {str(exc)[:100]})")
        snap["baseline"] = {"count": base["count"], "total": base["total"], "dates": base.get("dates", {}),
                            "now": base.get("now", base["count"]), "covered": ledger}
        say(f"== COVERAGE ON THE BENCHMARK LIST (the {base['total']} RacesIndia races of Nov 30): {base['count']} of "
            f"{base['total']} ({100 * base['count'] / base['total']:.1f}%)"
            + (f", {then(last_b['count'], prev)}" if last_b else "") + " ==")
        kept = base.get("kept") or []
        say(f"  {base.get('now', base['count'])} in this week's data, plus {len(kept)} we had earlier: a race stays counted once "
            "we've had it, also after it happens; only races whose terms ban crawling come off.")
        for s in kept:
            info = ledger.get(s, {})
            say(f"    {s}: " + (info.get("why") or f"in our data until {info.get('last') or '?'} ({info.get('date') or '?'})"))
        say("")
        try:  # Dec 6, 2026: which kinds of race the benchmark list still misses (the Dec 1 question)
            from categories import by_kind
            say("  By kind of race (read from each race's name):")
            for line in by_kind(only, base["missing"], NOT_INDIA, CANT):
                say(f"    {line}")
            say("")
        except Exception as exc:
            say(f"  (by kind of race: couldn't run, {type(exc).__name__}: {str(exc)[:100]})")
            say("")
        if wm and last_b and isinstance(last_b.get("dates"), dict):
            try:  # Dec 7, 2026: a race we had, that hasn't happened yet, and is gone: a crawler lost it
                lost = wm.lost_races(base.get("dates", {}), last_b["dates"], TODAY)
                if lost:
                    say(f"  Had {ago(prev)}, still upcoming, missing now ({len(lost)}):")
                    for line in lost:
                        say(f"    {line}")
                    say("")
                    attention.append(f"{len(lost)} race{'s' if len(lost) > 1 else ''} on the benchmark list we had {ago(prev)} "
                                     f"and that haven't happened yet {'are' if len(lost) > 1 else 'is'} missing now: "
                                     + ", ".join(lost[:5]) + (" ..." if len(lost) > 5 else ""))
            except Exception as exc:
                say(f"  (lost races: couldn't check, {type(exc).__name__})")
    watch, known = set(), {}
    if wm:
        try:  # Dec 7, 2026: RacesIndia's year-only addresses keep counting after Jan 1 (see coverage.py)
            watch, known = wm.racesindia_watch(WEEKS, wdir)
        except Exception as exc:
            notes.append(f"Couldn't read the earlier weeks' RacesIndia lists ({type(exc).__name__})")
    try:  # Dec 6, 2026
        cov = {"error": problem} if problem else coverage(wdir, events, watch=watch, known=known)
    except Exception as exc:
        cov = {"error": f"couldn't run ({type(exc).__name__}: {str(exc)[:120]})"}
    snap["ri_dates"] = {**known, **(cov.get("learned") or {})}
    if cov.get("error"):
        say(f"== COVERAGE: {cov['error']} ==")
        cov = {"missing": []}
    else:
        last = (prev or {}).get("coverage")
        snap["coverage"] = {"count": cov["count"], "total": cov["total"]}
        (wdir / "snapshot.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        say(f"== COVERAGE ON RACESINDIA'S LIST THIS WEEK (races from next month on, the Dec 1 rules): {cov['count']} of "
            f"{cov['total']} ({100 * cov['count'] / cov['total']:.1f}%)"
            + (f", {then(str(last['count']) + ' of ' + str(last['total']), prev)}" if last else "") + " ==")
        say(f"  automatic: {cov['automatic']}; checked by hand: {len(cov['hand'])}")
        for line in cov["hand"]:
            say(f"    {line}")
        for line in cov["hand_lost"] + [f"not counted, wrong match: {w}" for w in cov["wrong"]]:
            say(f"  ! {line}")
        cant = [m for m in cov["missing"] if any(re.search(p, m.split("/")[0]) for p, _ in CANT)]
        cov["missing"] = [m for m in cov["missing"] if m not in cant]
        say(f"  still missing: {len(cov['missing'])} (plus {len(cant)} we can't collect)")
        say("    " + ", ".join(cov["missing"]))

    say("")
    print(f"Accuracy: reading every listing's page again ({sum(not calendar_only(e) for e in events)} pages, about 20-30 "
          f"minutes)...", flush=True)
    try:
        lines = acc_lines = page_accuracy(events, wdir)
        say("== ACCURACY: every listing's own page read again (all of it is in accuracy.txt) ==")
        for line in lines[:150]:
            say(f"  {line}")
        if len(lines) > 150:
            say(f"  ... {len(lines) - 150} more lines in accuracy.txt")
    except Exception as exc:
        say(f"== ACCURACY: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")
    if wm:
        try:  # Dec 7, 2026
            snap["accuracy"] = nums = wm.accuracy_numbers(acc_lines)
            d, pd = nums.get("date"), ((prev or {}).get("accuracy") or {}).get("date")
            if d and d[1] >= 20:
                rate, before = d[0] / d[1], (pd[0] / pd[1] if pd and pd[1] else None)
                if rate < 0.9 or (before is not None and before - rate >= 0.05):
                    attention.append(f"Dates match the race's own page on {rate:.0%} of {d[1]} listings"
                                     + (f", {before:.0%} {ago(prev)}" if before is not None else ""))
        except Exception as exc:
            notes.append(f"Couldn't read the accuracy numbers ({type(exc).__name__})")

    say("")
    try:  # Dec 6, 2026
        from data_audit import data_audit
        audit, serious = data_audit(events, examples=2)
        say(f"== DATA AUDIT: odd values in this week's {len(events)} listings (every case is in data_audit.txt) ==")
        for line in audit or ["nothing odd"]:
            say(f"  {line}")
        (wdir / "data_audit.txt").write_text("\n".join(data_audit(events, examples=10**6)[0]) + "\n", encoding="utf-8")
    except Exception as exc:
        say(f"== DATA AUDIT: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")

    say("")
    print("Organizer check: about 15-25 minutes...", flush=True)
    try:
        lines = org_lines = organizer_check(events, wdir)
        say("== ORGANIZER CHECK: our dates, cities and distances on the organizers' own websites ==")
        for line in lines[:120]:
            say(f"  {line}")
        if len(lines) > 120:
            say(f"  ... {len(lines) - 120} more lines in organizer_check.txt")
    except Exception as exc:
        say(f"== ORGANIZER CHECK: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")

    say("")
    print("Terms and robots.txt watch: every source website, about 5-10 minutes...", flush=True)
    try:  # Dec 7, 2026
        import sites_watch
        sites, w_att, w_notes, w_lines = sites_watch.watch(results, (prev or {}).get("sites"), RobotsCache(),
                                                            log=lambda m: print(m, flush=True))
        snap["sites"] = sites
        attention += w_att
        notes += w_notes
        say(f"== TERMS AND ROBOTS.TXT WATCH: what our sources' robots.txt and terms say, against {since} ==")
        for line in w_lines + [f"! {a}" for a in w_att] + [f"- {n}" for n in w_notes]:
            say(f"  {line}")
    except Exception as exc:
        say(f"== TERMS AND ROBOTS.TXT WATCH: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")

    say("")
    if tavily and cov["missing"]:
        print(f"Searching again for {len(cov['missing'])} missing races...", flush=True)
        try:  # Dec 6, 2026: one failing search never loses the report
            cand, searches = recheck(cov["missing"], tavily, wdir)
            say(f"== NEW RACE CANDIDATES for Claude to check ({searches} searches; sites that refused us or whose "
                "terms ban crawling are skipped, and each page shows what its site's terms say) ==")
            for line in cand or ["none this week"]:
                say(f"  {line}")
        except (Exception, SystemExit) as exc:
            say(f"== NEW RACE CANDIDATES: couldn't run ({type(exc).__name__}: {str(exc)[:120]}) ==")
    else:
        say("== NEW RACE CANDIDATES: skipped (no Tavily key) ==" if not tavily else "== NEW RACE CANDIDATES: none missing ==")
    del tavily


    try:  # Dec 6, 2026: 50 races for a client sample
        import sample50
        skipped: list = []  # Dec 17, 2026: each race page is opened, and kept only if it shows our date, city, distances
        rows = sample50.pick(events, groups, fetch=sample50.PageFetcher(), skipped=skipped)
        for path in (wdir / "sample-50.tsv", FOR_CLAUDE / f"sample-50-{TODAY.isoformat()}.tsv"):
            sample50.write(rows, path)
        say("")
        say(f"== CLIENT SAMPLE: {len(rows)} races in aaa_for_claude/sample-50-{TODAY.isoformat()}.tsv: upcoming in the "
            "next 5 months, the most complete listings, only from sources with no terms problem, and only races whose "
            "page shows our date, city and distances ==")
        if skipped:
            say(f"  {len(skipped)} race(s) passed over because of their page (they stay in our data):")
            for name, why in skipped[:15]:
                say(f"  - {name}: {why}")
        if len(rows) < 50:
            notes.append(f"The client sample has {len(rows)} races, not 50: too few races fit its rules this week")
    except Exception as exc:
        say("")
        say(f"== CLIENT SAMPLE: couldn't make it ({type(exc).__name__}: {str(exc)[:120]}) ==")
    try:  # Dec 6, 2026: a failure here no longer loses the report
        summary = sales_summary(events, groups, snap_m, base, last_b, new, moved, acc_lines, org_lines, first_week=not prev,
                                 when=ago(prev))
    except Exception as exc:
        summary = [f"The summary couldn't be written ({type(exc).__name__}: {str(exc)[:120]}). Don't forward "
                   "anything; send Claude the weekly report."]
    FOR_CLAUDE.mkdir(parents=True, exist_ok=True)
    for path in (wdir / "summary-for-sales.txt", FOR_CLAUDE / f"summary-for-sales-{TODAY.isoformat()}.txt"):
        path.write_text("\n".join(summary) + "\n", encoding="utf-8")
    say("")
    say(f"== SUMMARY FOR SALES: aaa_for_claude/summary-for-sales-{TODAY.isoformat()}.txt (forward it once Claude has "
        "seen this report) ==")
    if wm:
        try:  # Dec 7, 2026: one line per saved week
            say("")
            say("== TRENDS: one line per week (listings, different races, the benchmark list, RacesIndia's list this week, "
                "dates right on the race's own page, crawlers that failed or found nothing) ==")
            for line in wm.trend_lines(WEEKS, snap):
                say(f"  {line}")
        except Exception as exc:
            say(f"== TRENDS: couldn't make them ({type(exc).__name__}: {str(exc)[:100]}) ==")
    (wdir / "snapshot.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    notes = [f"RacesIndia: {x}" for x in SITEMAP_NOTE] + notes
    if problem_fetch:
        notes.insert(0, f"Code: {problem_fetch}")
    attention = [" ".join(str(x).split()) for x in attention]  # one line each, whatever an error message held
    notes = [" ".join(str(x).split()) for x in notes]
    verdict = {"date": TODAY.isoformat(), "status": "attention" if attention else "ok", "attention": attention,
               "notes": notes}
    (wdir / "verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    shown = [f"  ! {a}" for a in attention[:15]] + ([f"  ! ... and {len(attention) - 15} more in the sections below"]
                                                     if len(attention) > 15 else [])
    top = ([f"VERDICT: NEEDS ATTENTION ({len(attention)})"] + shown if attention
           else ["VERDICT: nothing needs attention"]) + (["  Notes:"] + [f"  - {n}" for n in notes] if notes else [])
    LOG[1:1] = [""] + top + ([""] if LOG[1:2] != [""] else [])
    print("\n".join(top), flush=True)
    REPORT_FILES.clear()
    (wdir / "report.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    (FOR_CLAUDE / f"weekly-report-{TODAY.isoformat()}.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    print(f"\nDone. The report is in the aaa_for_claude folder at the top of your Files panel: "
          f"weekly-report-{TODAY.isoformat()}.txt. Attach it for Claude.\n"
          f"The summary for sales is next to it: summary-for-sales-{TODAY.isoformat()}.txt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
