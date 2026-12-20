# India race pages crawler

Collects Indian races that none of our listing-website crawlers cover, from each race's own page (its website or its
registration page). Uses the shared helper in `crawler/_shared`.

- `races.json` is a checked list: for each race its page, name, city, start/end date and event type. Every entry was
  found by a web search and its date checked by hand against the words on the page (Dec 1, 2026).
- Each run re-reads every page (robots.txt checked for each page, at least 2 seconds between requests to a site) and
  sends a race only if the page still shows the race's name and the confirmed date, either in the text ("14 Feb
  2027", "February 14, 2027", "14-02-2027", "23 - 28 August 2027") or in the page's JSON-LD (times in UTC are read
  as Indian dates). Otherwise it is skipped and logged: "confirmed date no longer on the page", "page gone",
  "robots.txt does not allow it", so a moved or cancelled race is never sent with an old date.
- A page that lists several races (Pinkathon's cities) gives each of them `date_after`, usually its city: the date
  then counts only when it is the first date written right after that word, so one city's date can never confirm
  another's.
- A website that is down or answers 429/5xx is skipped for that run; the other websites still run.
- No distances are sent: the pages write them too differently to read reliably. Event type comes from the checked
  list. Stable ID: `racepages-<id>`. Status is always `draft`, tagged `date-confirmed-on-page`.

Production: set `RACEPAGES_MAX_EVENTS_PER_RUN` to at least the number of races in the list (133 on Dec 17, 2026);
the default cap of 25 would stop the run early. Live dry run on Dec 1, 2026: 84 of 84 pages show their race and date.

Adding a race or next year's edition = one entry in `races.json` (id, name, url, city, start_date, optional
end_date, event_type, organizer and date_after), checked by hand on its page first. No code change.

Organizer: sent only where the race's page names an organization as its organizer (read by hand on Dec 2,
2026: 44 of 84). Never a person's name, and never the ticketing website.

```bash
pip install -r crawler/_shared/requirements.txt -r crawler/racepages/requirements.txt
python -m unittest discover -s crawler/racepages/tests -v
python crawler/racepages/racepages_worker.py --dry-run
python crawler/racepages/racepages_worker.py --claim-only
```
