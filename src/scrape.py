"""
Scrape listings into the import inbox.

    python src/scrape.py emlakjet

Writes data/imports/emlakjet/emlakjet-<timestamp>.json; the next
`python src/main.py` run imports it. Nothing is written to the database
here.
"""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import main
from database import db_manager
from scrapers import emlakjet
from scrapers.polite_fetcher import MIN_DELAY, PoliteFetcher


SCRAPERS = {
    "emlakjet": emlakjet
}


def parse_args(argv):

    parser = argparse.ArgumentParser(
        description="Scrape rental listings into data/imports/."
    )
    parser.add_argument("site", choices=sorted(SCRAPERS))
    parser.add_argument(
        "--max-details",
        type=int,
        default=30,
        help="Maximum listing pages opened per run (default 30)."
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=emlakjet.MAX_PAGES,
        help=(
            "Maximum search pages per district and room type "
            f"(default {emlakjet.MAX_PAGES}); reading stops earlier once "
            "prices pass the budget."
        )
    )
    parser.add_argument(
        "--recheck-missing-metro",
        action="store_true",
        help=(
            "Open the pages of stored listings without a metro walking "
            "time again to fill it in (counts toward --max-details)."
        )
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=8.0,
        help=f"Seconds between requests (default 8, minimum {MIN_DELAY:g})."
    )

    return parser.parse_args(argv)


def write_records(records, site, now=None):
    """Write records atomically into the site's inbox folder."""

    folder = Path(main.IMPORTS_DIR) / site
    folder.mkdir(parents=True, exist_ok=True)

    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    target = folder / f"{site}-{stamp}.json"

    # The inbox only reads *.json, so a half-written file is never imported.
    partial = target.with_name(target.name + ".part")
    partial.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    os.replace(partial, target)

    return target


def run(argv=None, fetcher=None):

    main.configure_console()
    args = parse_args([] if argv is None else argv)
    module = SCRAPERS[args.site]

    profile = main.load_search_profile()

    if fetcher is None:
        fetcher = PoliteFetcher(module.BASE_URL, delay=args.delay)

    print(f"Scraping {args.site} (one request every {fetcher.delay:g}s)...")

    # Listings already stored need no listing page request.
    db_manager.initialize_database()
    # With --recheck-missing-metro, stored listings without a metro
    # walking time count as new: their page is opened again and the
    # walking time is filled in (one-off, for listings stored earlier).
    known_ids = db_manager.get_source_listing_ids(
        module.SOURCE, with_metro_only=args.recheck_missing_metro
    )

    result = module.scrape(
        profile,
        fetcher,
        max_details=max(args.max_details, 0),
        pages=max(args.pages, 1),
        known_ids=known_ids,
        log=lambda line: print(main.safe_text(line))
    )

    records = result["records"]

    if result["stopped"]:
        print(f"\nSTOPPED: {main.safe_text(result['stopped'])}")

    print(f"Requests: {fetcher.request_count} | Listings saved: {len(records)}")

    if records:
        target = write_records(records, module.SOURCE)
        print(f"Written: {target}")
        print("Run `python src/main.py` to import and evaluate them.")

    # Exit code 1 tells a scheduler that the site stopped us.
    return 1 if result["stopped"] else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
