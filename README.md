# Istanbul Rental Scout

A command-line tool that collects rental listings, stores them in SQLite,
filters them against a personal search profile, ranks matching listings with
a weighted score and prepares a notification report.

```
sources (JSON / CSV) → normalize → SQLite → filter → score → report
```

## Requirements

- Python 3.10 or newer
- One dependency: `python-dotenv` (used only for email settings)

## Setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install pytest          # only needed to run the tests
```

## Running

### Normal execution

```powershell
python src/main.py
```

A normal run imports the files waiting in `data/imports/`, then filters,
scores and reports on the listings in the database. With no files waiting,
it skips ingestion and reports on the listings already stored.

### Importing listings

Export listings from a website as `.json` or `.csv` and put the file in a
folder named after the website:

```
data/imports/
  emlakjet/
    2026-12-07.csv
  hepsiemlak/
    export.json
```

- **The folder name is the source.** Use lowercase letters, digits, `_` or
  `-`. Always put exports of the same website in the same folder: a listing
  is identified by (folder, listing id), so a later export updates the
  stored listing and records the price change instead of adding a
  duplicate.
- **Imported files are moved** to `data/imports/<website>/processed/`, so an
  old export is never read again. A file stays in the inbox, and is retried
  next run, if it cannot be read, a record fails to save, or none of its
  records is valid (usually wrong column names).
- If several files are waiting, older files are imported first.
- `data/imports/` is git-ignored.

Accepted columns (English or Turkish name):

| Field | Columns | Required |
|---|---|---|
| Listing id | `source_listing_id`, `listing_id`, `id`, `ilan_no` | yes |
| Title | `title`, `baslik` | yes |
| Price | `price`, `fiyat` (`27500`, `27.500 TL`, `₺27 500`) | yes |
| District | `district`, `ilce` | yes |
| Room type | `room_type`, `rooms`, `oda_sayisi` | yes |
| URL | `listing_url`, `url`, `link` | yes |
| Neighborhood | `neighborhood`, `mahalle` | no |
| Furnished | `furnished`, `esyali` (`evet`/`hayır`, `eşyalı`/`eşyasız`, `yes`/`no`) | no |
| Building age | `building_age`, `bina_yasi` | no |
| Metro walk (min) | `metro_walking_minutes`, `metro_distance` | no |
| Coordinates | `latitude`/`lat`/`enlem`, `longitude`/`lng`/`lon`/`boylam` | no; used to estimate the metro walk when it is not given |

See `data/sample_listings.json` and `data/sample_listings.csv` for examples.

### Scraping listings

```powershell
python src/scrape.py emlakjet
python src/main.py
```

`scrape.py` reads the search pages of every district and room type in the
search profile, filtered by room type and sorted cheapest first
(`/kiralik-daire/istanbul-pendik?filtreler=oda-sayisi=2-1&siralama=dusuk-fiyat&sayfa=2`).
It stops reading once a page passes the budget plus the 15% watch margin,
so every listing within the budget is seen however many pages a district
has (at most 10 pages, `--pages`). For results that fit the budget and
district it opens the listing page (for furnished status and building age)
and writes them to `data/imports/emlakjet/`. The next `main.py` run imports
them.

Listings already in the database are not opened again: their record only
carries what the search page shows (price, title, location), so price
changes are still tracked; details missing from it (furnished status,
building age) keep their stored value.

Every import records when a listing was last seen. A listing not seen for
14 days has probably been removed from the site and is no longer
evaluated; if it shows up again (e.g. its price fell back into range), it
is evaluated again. New listings beyond the per-run limit are left
for the next run instead of being saved without details; a large backlog
is worked off over several runs.

Listings up to 15% above the budget are saved too (their pages are opened
last), so a price drop into the budget can be detected. They are not
reported while they are above the budget.

The scraper is deliberately slow and stops instead of pushing through:

- robots.txt is checked before every request; if it cannot be read, nothing
  is requested.
- One request every 8 seconds (`--delay`, minimum 5); at most 30 listing
  pages per run (`--max-details`; the daily task uses 60).
- On HTTP 403/429/503 or a bot-check page it stops and exits with code 1.
  It never retries, changes identity or solves challenges.
- Seller names and phone numbers are not collected.

emlakjet gives no metro distance, but its listing pages contain the
listing's coordinates. From them the walking time to the nearest metro or
Marmaray station is estimated (see below).

### Metro walking time

`config/rail_stations.json` holds the M4, M5, M8 and Marmaray stations on
the Anatolian side (only those in use; lines under construction are left
out until they open). For a listing with coordinates but no given walking
time, the nearest station is found and the walk estimated as the
straight-line distance × 1.3 (streets are not straight) at 80 m per
minute. The report shows it as `7 min to Kartal (M4), estimate`.

Listing coordinates are set by the seller and may be approximate, so treat
the time as a guide. Metrobüs, bus and ferry stops are not counted.

When a line or station opens, rebuild the station file (about 15 requests
to Wikidata, 6 seconds apart; station data CC0):

```powershell
python scripts/update_stations.py
```

Listings stored before coordinates were read have no walking time. A
one-off run opens their pages again and fills it in (only missing values
are filled; nothing else stored is changed):

```powershell
python src/scrape.py emlakjet --recheck-missing-metro
python src/main.py
```

### Trying it with sample data

The bundled files in `data/` contain test listings. They are only ingested
with an explicit flag, and never into the default database:

```powershell
$env:RENTAL_SCOUT_DB_PATH = "$env:TEMP\scout_sample.db"
python src/main.py --use-sample-data
```

Without `RENTAL_SCOUT_DB_PATH` pointing to a separate file, the command
refuses to run (exit code 2) before touching any database.

### Database location

| Setting | Path |
|---|---|
| Default | `data/rental_scout.db` |
| Override | environment variable `RENTAL_SCOUT_DB_PATH` |

The override is read when the program starts. Set it in the shell; it is not
read from `.env`.

## Search profile

Preferences live in `config/search_profile.json`:

| Field | Meaning |
|---|---|
| `room_types` | The room layouts searched, each with its own budget (see below) |
| `…budget.min` / `…budget.max` | Monthly rent range (TRY) for that room layout |
| `…budget.unfurnished_max` | Optional lower maximum for unfurnished flats (e.g. 35000 while `max` is 40000) |
| `locations` | Preferred districts. Turkish spellings are matched loosely: `Üsküdar`, `ÜSKÜDAR` and `Uskudar` are the same |
| `furnished` | Preferred furnished status |
| `furnished_required` | `true` (default): other status is rejected. `false`: other status is allowed but gets half the furnished points |
| `transport.maximum_walking_minutes` | Maximum walk to the metro (25); longer walks are rejected |
| `transport.preferred_walking_minutes` | Walks up to this (10) get full transport points; the points fall to 0 at the maximum |
| `scoring` | Weights of the score criteria (price, location, transport, building, listing quality, furnished). Leave out `furnished` to not score it |

```json
"room_types": [
  {"rooms": "2+1", "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000}},
  {"rooms": "3+1", "budget": {"min": 20000, "max": 45000, "unfurnished_max": 40000}}
]
```

Each listing is filtered and its price scored against the budget of its own
room layout (`2 + 1` matches `2+1`); the scraper searches every layout. All
other settings are shared. A profile may instead use a single top-level
`rooms` and `budget`.

## How listings are evaluated

1. **Normalization** maps Turkish and English field names
   (`fiyat`/`price`, `ilce`/`district`, …) to one model. Invalid records
   are skipped and reported; one bad record never stops the batch.
   Malformed prices (negative, zero, decimal comma, two numbers glued
   together, above ₺10,000,000) are rejected rather than guessed.
2. **Filtering** sorts each listing into:
   - `MATCH`: meets every requirement
   - `REVIEW`: nothing violated, but information is missing
   - `REJECTED`: at least one requirement is violated
3. **Scoring** ranks listings from 0 to 100. Missing optional data
   (e.g. building age, metro distance) is left out of the weighting instead
   of counting as zero; `Data coverage` shows how much of the weight was
   available. With a `furnished` weight, a flat matching the furnished
   preference gets 100 points for it and the other status 50.
4. **Report** lists the `MATCH` listings, then a separate **TO CHECK**
   section: `REVIEW` listings whose only missing information is the metro
   distance (some sources, such as emlakjet, never provide it).
   A flat re-posted under another listing ID (same source, title, price,
   district, neighborhood and room type) is shown once, with the other
   copies as `Also listed as:` links. Both rows stay in the database.
5. **Duplicates** are prevented by the key (source, listing ID). Running
   ingestion again updates prices and records price history instead of
   adding rows.

## Notifications

SMTP settings are described in `.env.example`; never commit a real `.env`
file. Email is only sent with `--send-email`.

- `python src/main.py` prints the report (dry run): no email, nothing is
  marked as notified, so the same listings appear on every run.
- `python src/main.py --write-report` writes new listings to
  `data/reports/rapor-<date-time>.txt` (first line: a short summary) and
  an `.html` version with clickable titles, and marks them as reported, so
  each listing is reported once. No file is written when there is nothing
  new.
- `python src/main.py --write-report --send-email` also emails the report
  (plain text plus HTML with clickable links). Listings are marked as
  reported only after the email was sent; if sending fails, the report
  file is still written, the exit code is 3 and the listings are retried
  on the next run.

Every listing in the report shows its link right below the title and its
source and listing number (e.g. `emlakjet #20172041`).

**Price drops.** Price changes are kept in `price_history`. When a listing
that was already reported becomes cheaper, it appears once in a
**PRICE DROPS** section at the top of the next report
(`36000 TL (was 38000 TL, -2000 TL)`). A further drop is reported again.
A new listing that dropped shows the same note next to its price.

## Listing panel

The report only shows what is new. The panel, `data/reports/panel.html`,
shows every listing still on the site (seen in the last 14 days) in three
tabs: **Uygun** (suitable), **Kontrol et** (metro or other information
missing) and **Elenen** (rejected, with the reason). It has filters
(district, rooms, maximum price and metro minutes, new in the last 24
hours, price dropped, furnished only), sorting by score, price, metro
time or date, and per listing the price history, first/last seen, when
it was reported and re-posted copies.

Every daily run rebuilds it. To rebuild it by hand (nothing is imported
or reported):

```powershell
python src/build_panel.py
```

It is a single file that loads nothing from the internet; the data is
embedded in it and stays on this computer.

### Opportunities (Fırsatlar)

The panel opens on the **Fırsatlar** tab: suitable listings sorted by an
opportunity score (0-100) built for the places you go to often, set in
`destinations` of the search profile (now Marmara Üniversitesi RTE
Külliyesi and Kadıköy):

- **Trip time** to each destination, estimated without any request
  (`src/analysis/commute.py`): walk or bus to a station, M4 / M5 / M8 /
  Marmaray with waits and transfers, then walk or bus to the place; or
  directly when that is faster. Expect about ±10 minutes. Full points up
  to `good_minutes`, none from `max_minutes`.
- **Comparable price** (`src/analysis/market.py`): the median of other
  listings with the same rooms and furnished status in the neighborhood
  (or district when there are fewer than 4). Only listings around the
  budget are scraped, so the median is a little below the whole market.
- The listing's normal **score**.

Weights are in `opportunity` and each destination's `weight`. Listings
at or above `badge_score` get a **Fırsat** badge. Trip times need the
listing's coordinates; for listings stored before coordinates were
kept, fill them in once from the import files:

```powershell
python scripts/backfill_coordinates.py
```

### Deleting listings

The "Kiralık İlan Paneli" desktop shortcut (made by the schedule
installer) opens the panel through a small local server:

```powershell
python src/panel_server.py
```

Served this way, each listing has a **Sil** button. A deleted listing
(and its re-posted copies) goes into the `hidden_listings` table. A copy
posted later under a new listing number (same title, price, district,
neighborhood and rooms, see "duplicates") is deleted automatically on
the next run or panel load; a re-post at another price is not. It is
never reported again, price drops included, and moves to the
**Silinen** tab, where **Geri al** brings it back. Use it for flats you
would not rent at any price. Its listing page is not opened again; its
price is still recorded from the search pages.

The server listens on 127.0.0.1 only, changes data only with a random
token from the page it served, and stops after 30 idle minutes. Opened
directly as a file, the panel has no delete buttons.

## Daily automatic run (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1            # every day at 20:00
powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1 -Time 09:00
powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1 -Remove
```

The task `IstanbulRentalScout` runs `scripts\run_daily.ps1`: scrape
emlakjet, then `main.py --write-report --send-email`. When a new report is
written, it is emailed and a Windows notification appears; clicking it
opens the report. Problems (scraper stopped by the site, email not sent,
evaluation failed) also show a notification.
Everything is logged to `data\logs\run-<date>.log` (kept 60 days).

The task runs only while you are logged on, and catches up after the
computer was off. Before scraping it waits up to 10 minutes for the network
(a run right after wake-up used to fail on the first request), and a scrape
that stops on a network error is retried twice, 2 minutes apart. A stop for
403/429/captcha is never retried. It starts without a console window through
`scripts\run_hidden.vbs`, which passes on the exit code, so a failed run
shows in Task Scheduler's "Last Run Result"; after updating the project, run the install command again to apply
changes to the task. It runs the code in the project folder as it is, so keep
the folder on a branch that contains `scripts\` (for example `main`).
`data/reports/` and `data/logs/` are git-ignored.

## Tests

```powershell
python -m pytest
```

Every test runs against a temporary database. An automatic fixture in
`tests/conftest.py` redirects the database path for every test, so the test
suite cannot modify `data/rental_scout.db` or move files in `data/imports/`.

## Project structure

```
config/                 search profile, rail stations
scripts/                daily task, schedule installer, station update
data/                   sample listings; imports/ inbox and the local
                        database (both git-ignored)
src/
  main.py               command-line entry point
  scrape.py             scraper entry point (writes to data/imports/)
  scrapers/             polite HTTP client and site scrapers
  collectors/           JSON and CSV readers
  processing/           normalizer (raw record → Listing)
  pipeline/             ingestion (collect → normalize → save), import inbox
  database/             SQLite access and price history
  analysis/             filter and scoring engines
  notifications/        report, notification log, email
  models/               Listing data model
tests/                  pytest suite
```
