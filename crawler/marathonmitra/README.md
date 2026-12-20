# MarathonMitra crawler

MarathonMitra granted permission to collect its public event listings.

## Contract

* Source key: `marathonmitra`
* Discovery: `https://marathonmitra.com/sitemap.xml` → `/events/<slug>` pages, plus the upcoming-events list
  `/events?status=upcoming&page=N`, because the sitemap lists only about 100 event pages. The list is read page by page
  up to the page count it shows ("Page 1 of 15"), or, when no count is shown, until a page adds nothing new; never
  more than `MARATHONMITRA_MAX_PAGES` pages (default 1). If a race turns up on two pages of one read, the list moved
  while it was read, so it is read once more. (The weekly run on Dec 14, 2026 read 14 list pages and missed 23
  upcoming races that were all on the list again on Dec 17; the old rule stopped at the first page that added
  nothing new.) On Nov 30, 2026 the whole list took 15 pages and gave 225 event pages
  (robots.txt allows `/events` and the sitemap; `/api/` and `/_next/` are disallowed and never used)
* robots.txt is read once per run and every page the run reads (the sitemap, each list page and each event page)
  is checked against it first; a page it disallows is skipped and logged (`robots.txt disallows the page`)
* Extraction: the schema.org `SportsEvent` JSON-LD block on each event page
* Stable ID: `marathonmitra-<slug>`, with the race year appended when the slug has none
* Import status: always `draft`
* Labels follow the approved MarathonTracks crawler: `event_type` comes from the longest distance on offer
  (a race named "Marathon" with only 5K/10K is `other`); distances use 42.195/21.0975 km; `distance` is sent;
  tags use runners' short labels (`21.1K`, `42.2K`). Walkathons are kept (`other`)
* Prices: read from the fee lines in "About This Event" ("Registration Fee: ₹1,500 + GST", "Price: ₹1,399
  (30% off)"), as listed, before GST. An early-bird price counts while its stated end date hasn't passed. The
  structured price is never used: it shows `0` even when fees are listed
* Registration status: only from the page's words ("registrations closed", or a stated last date of
  registration that has passed); never from the Register button or the "in stock" tag, which every page shows
* Not collected: images, coordinates
* Long description: "About This Event" text, with emails/phones/WhatsApp links removed,
  sent as `raw_detail_text` with `raw_detail_status=pending`

## Commands

```bash
python -m unittest discover -s tests            # offline: samples/ has 5 real pages (contact details redacted)
python marathonmitra_worker.py --dry-run --limit 3   # fetch and parse, no platform writes
python marathonmitra_worker.py --claim-only          # claim one platform task and run it
```

`--claim-only` imports automatically, with no manual switch, the same as the approved crawlers.

## Organizer date corrections
A few races are listed with a date that differs from the organizer's own website. Those were checked by hand and are
listed in `ORGANIZER_DATES` in the worker. The crawler uses the organizer's date, tags the race
`date-corrected-organizer` and says so in `raw_detail_text`. It only applies while the source still shows the old date.
