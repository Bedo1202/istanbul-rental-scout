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

A normal run ingests the configured real sources (`DATA_SOURCES` in
`src/main.py`), then filters, scores and reports on the listings in the
database. No real sources are configured yet, so a normal run skips
ingestion with a message and only reports on listings already stored.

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
| `budget.min` / `budget.max` | Monthly rent range (TRY) |
| `locations` | Preferred districts. Turkish spellings are matched loosely: `Üsküdar`, `ÜSKÜDAR` and `Uskudar` are the same |
| `rooms` | Room layout, e.g. `2+1` (`2 + 1` also matches) |
| `furnished` | Whether the flat must be furnished |
| `transport.maximum_walking_minutes` | Maximum walk to the metro |
| `scoring` | Weights of the score criteria (price, location, transport, building, listing quality) |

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
3. **Scoring** ranks `MATCH` listings from 0 to 100. Missing optional data
   (e.g. building age) is left out of the weighting instead of counting as
   zero; `Data coverage` shows how much of the weight was available.
4. **Duplicates** are prevented by the key (source, listing ID). Running
   ingestion again updates prices and records price history instead of
   adding rows.

## Notifications

Email delivery is currently in **dry-run mode**: the report is printed, no
email is sent and nothing is marked as notified. SMTP settings are described
in `.env.example`; never commit a real `.env` file.

## Tests

```powershell
python -m pytest
```

Every test runs against a temporary database. An automatic fixture in
`tests/conftest.py` redirects the database path for every test, so the test
suite cannot modify `data/rental_scout.db`.

## Project structure

```
config/                 search profile
data/                   sample listings (and the local database, git-ignored)
src/
  main.py               command-line entry point
  collectors/           JSON and CSV readers
  processing/           normalizer (raw record → Listing)
  pipeline/             ingestion: collect → normalize → save
  database/             SQLite access and price history
  analysis/             filter and scoring engines
  notifications/        report, notification log, email
  models/               Listing data model
tests/                  pytest suite
```
