# MarathonTracks crawler (World Endurance platform)

Independent worker for https://www.marathontracks.com. It follows the platform contract (2026-07):
Bearer API only, `status: "draft"`, stable `source_id`, no AI calls, no images, robots.txt respected.

## Run
```bash
pip install -r requirements.txt
python marathontracks_worker.py --dry-run --limit 3   # parse and print, never calls the platform
python marathontracks_worker.py --claim-only          # claim one task, crawl, push, finish
python -m unittest discover -s tests -v               # offline tests
```
Expects `../_shared/event_worker_common.py`. Exit code 0 when there is no queued task; 1 on a failed task;
2 when a dry run is stopped by robots/access rules.

## Scope: facts only (v1)
Collected: name, dates, city, country, distances, event type, registration status, fee floor (INR),
course type, organizer name, certification label, state (as a tag), links.

Deliberately NOT collected: about/summary text (`desc_*`, `raw_detail_*`), images, elevation gain (the platform
has no field; `altitude_m` is altitude, not gain), organizer emails/phones. The source's terms bar copying content
without written permission; revisit if permission is granted.

## Field mapping
| Platform field | Source |
|---|---|
| `source_id` | `marathontracks-<slug>` (see open item below) |
| `source_url` | `details.php?slug=...` page |
| `name_en` | page title (h1) |
| `country_code`, `city` | "Location" block ("India" -> `IN`); the event is rejected if either is missing |
| `start_date`, `end_date` | "Race day"; reversed or impossible dates reject the event |
| `event_type` | distances: >=50 km or "ultra" -> `ultra`; trail -> `trail`; >=42 km -> `marathon`; >=21 km -> `half_marathon`; triathlon/cycling keywords; else `other` |
| `distance` | normalised list, e.g. `Half` -> `21.0975 km`; unknown labels kept verbatim |
| `official_url` | `Official Website:` URL in the about text > organizer website > the MarathonTracks page |
| `registration_status` | exact badge: Reg. open / Early bird / Closing soon -> `open`; Registration closed / Completed -> `closed`; Coming soon -> `unknown`; anything else omitted |
| `price_min`, `price_currency` | "₹N onward" / "from ₹N" -> N, `INR` |
| `course_type` | Terrain Road/Trail/Mountain/Mixed; otherwise omitted |
| `organizer_name`, `certification_type` | "Organizer details" name; "Certification" value unless "Not certified" |
| `event_format` | `virtual` only if the name or distance labels say so; otherwise `in_person` |
| `tags` | state, terrain, distance labels |
| `status` | always `draft` |

## Modes
`latest`: events still running or upcoming inside the date window. `backfill`: events wholly inside a past window
(set `CRAWLER_MODE=backfill`, `CRAWLER_INCLUDE_PAST=true`, and `CRAWLER_DATE_FROM/TO`). Priority terms only reorder
candidates; nothing is dropped or scored.

## Safety behaviour
- robots.txt disallowed or unconfirmed -> stop before any page is scraped (`ROBOTS_DISALLOWED` / `ROBOTS_UNCONFIRMED`).
- HTTP 401/403/429 on any page -> stop the run (`ACCESS_DENIED`). Crawl-delay from robots.txt is honoured.
- One unparseable page is skipped and logged; the run continues.

## Open items
- `source_id` uses the URL slug. If the race pages expose a stable numeric listing ID, switch `stable_id(...)` in
  `to_event` to use it, so a slug rename cannot create duplicates.
- `samples/` are synthetic fixtures that mirror the page structure with invented text. Check the parser against real
  saved pages before the first production run.
- Backfill only returns past races if the source listing exposes them.

## Organizer date corrections
A race whose date on MarathonTracks differs from the organizer's own website (checked by hand) is listed in
`ORGANIZER_DATES`. The crawler uses the organizer's date, tags the race `date-corrected-organizer` and says so in
`raw_detail_text`, only while MarathonTracks still shows the old date.
