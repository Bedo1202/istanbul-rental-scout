
import argparse
import json
import os
import sys
from pathlib import Path

from analysis.filter_engine import filter_listings
from analysis.scoring_engine import score_listing

from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector

from database import db_manager
from database.db_manager import get_all_listings

from pipeline.ingestion import SourceConfig, run_ingestion

from notifications.report_generator import generate_report
from notifications.notification_manager import (
    get_unnotified_listings,
    mark_listings_notified
)
from notifications.email_notifier import send_email


PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Real data sources ingested during normal execution.
# No real sources are configured yet; add them here when available.
DATA_SOURCES = []

# Bundled sample files (TEST listings). Only ingested with the explicit
# --use-sample-data flag, and never into the default database.
# Source labels are part of the deduplication key (source, listing id).
# Changing them would duplicate every listing already in the database.
SAMPLE_DATA_SOURCES = [
    SourceConfig(
        "json_import",
        JSONCollector,
        PROJECT_ROOT / "data" / "sample_listings.json"
    ),
    SourceConfig(
        "csv_import",
        CSVCollector,
        PROJECT_ROOT / "data" / "sample_listings.csv"
    )
]

# Maximum number of record errors printed per source.
MAX_ERRORS_SHOWN = 5

# Maximum length of source-derived text (IDs, error messages) printed.
MAX_TEXT_SHOWN = 120


def safe_text(value, limit=MAX_TEXT_SHOWN):
    """
    Make source-derived text safe to print to a terminal.

    Control characters (e.g. ANSI escape sequences such as
    "\\x1b[31m") are replaced with "?", so data from a listing source
    cannot change the terminal's colours, cursor or title. Long values
    are truncated.
    """

    text = "".join(
        char if char.isprintable() else "?"
        for char in str(value)
    )

    if len(text) > limit:
        text = text[:limit] + "..."

    return text


def configure_console():
    """
    Replace characters the output encoding cannot represent.

    When stdout is redirected (file, pipe, scheduled task), Windows uses
    the legacy code page (e.g. cp1254), which cannot encode characters
    such as "₺" or emoji. Without this, printing source data would raise
    UnicodeEncodeError and abort the run. Streams that do not support
    reconfigure() (e.g. some test capture streams) are left unchanged.
    """

    reconfigure = getattr(sys.stdout, "reconfigure", None)

    if callable(reconfigure):
        reconfigure(errors="replace")


def parse_args(argv):
    """Parse command-line arguments."""

    parser = argparse.ArgumentParser(
        description="Istanbul Rental Scout"
    )

    parser.add_argument(
        "--use-sample-data",
        action="store_true",
        help=(
            "Ingest the bundled sample files instead of the configured "
            "sources. Requires RENTAL_SCOUT_DB_PATH to point to a "
            "non-default database."
        )
    )

    return parser.parse_args(argv)


def _normalized_path(path):
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def is_default_database(path):
    """Return True if path refers to the default (live) database file."""

    default = db_manager.DEFAULT_DB_PATH

    if Path(path).exists() and Path(default).exists():
        return os.path.samefile(path, default)

    return _normalized_path(path) == _normalized_path(default)


def run_ingestion_stage(sources):
    """Ingest the given sources and print a summary."""

    print("\nINGESTION")
    print("=========")
    print(f"Database: {db_manager.DB_PATH}")

    if not sources:
        print(
            "No data sources configured. Ingestion skipped; "
            "continuing with existing database listings.\n"
            "To try the application with sample data, run with "
            "--use-sample-data and RENTAL_SCOUT_DB_PATH set to a "
            "separate database."
        )

    summary = run_ingestion(sources)

    for item in summary["sources"]:

        print(f"\n[{item['source']}] {item['file']}")

        if item["status"] == "failed":
            error = item["source_error"]
            print(
                f"Source skipped: {error['error_type']}: "
                f"{safe_text(error['message'])}"
            )
            continue

        counts = item["counts"]

        print(f"Records: {item['records']}")
        print(
            f"Inserted: {counts['inserted']} | "
            f"Price updated: {counts['price_updated']} | "
            f"Unchanged: {counts['unchanged']} | "
            f"Invalid: {counts['invalid']} | "
            f"Failed: {counts['failed']}"
        )

        for error in item["errors"][:MAX_ERRORS_SHOWN]:
            print(
                f"  - record #{error['index']} "
                f"(id: {safe_text(error['record_id'] or 'unknown')}) "
                f"[{error['stage']}] "
                f"{error['error_type']}: {safe_text(error['message'])}"
            )

        hidden = len(item["errors"]) - MAX_ERRORS_SHOWN

        if hidden > 0:
            print(f"  ... and {hidden} more errors")

    if sources and summary["failed_sources"] == len(sources):
        print(
            "\nWARNING: All sources failed. "
            "Continuing with existing database listings."
        )

    return summary


def load_search_profile():
    """Load the user's search preferences."""

    profile_path = (
        PROJECT_ROOT / "config" / "search_profile.json"
    )

    with open(
        profile_path,
        "r",
        encoding="utf-8"
    ) as file:

        return json.load(file)



def process_notifications(scored_listings):

    print("\nNOTIFICATION SYSTEM")
    print("===================")

    new_listings = get_unnotified_listings(
        scored_listings
    )

    print(f"New listings: {len(new_listings)}")

    if not new_listings:
        print("No new listings to notify.")
        return

    report = generate_report(new_listings)

    # DRY RUN: Do not send emails during testing
    print("\nDRY RUN MODE")
    print("============")
    print("Email sending is disabled.")
    print("\nGENERATED REPORT")
    print("================")
    print(report)

    print("\nNotification integration test completed.")



def main(argv=None):
    """
    Run the application.

    argv defaults to no arguments (normal execution), so programmatic
    calls never pick up unrelated command-line arguments.
    Returns a process exit code.
    """

    configure_console()

    args = parse_args([] if argv is None else argv)

    print("ISTANBUL RENTAL SCOUT")
    print("=====================")

    if args.use_sample_data:

        # Checked before any database access.
        if is_default_database(db_manager.DB_PATH):
            print(
                "\nERROR: --use-sample-data refuses to write sample "
                "listings into the default database:\n"
                f"  {db_manager.DB_PATH}\n"
                "Set RENTAL_SCOUT_DB_PATH to a separate database file."
            )
            return 2

        print("\nSAMPLE DATA MODE")
        sources = SAMPLE_DATA_SOURCES

    else:
        sources = DATA_SOURCES

    # 0. Ingest sources into the database
    run_ingestion_stage(sources)

    # 1. Load search profile
    profile = load_search_profile()

    # 2. Retrieve listings from database
    listings = get_all_listings()

    print(f"\nTotal listings: {len(listings)}")

    # 3. Filter listings
    results = filter_listings(
        listings,
        profile
    )

    print("\nFILTERING RESULTS")
    print("=================")

    for status, items in results.items():
        print(f"{status}: {len(items)}")

    # 4. Score matching listings
    scored_listings = []

    for item in results["MATCH"]:

        listing = item["listing"]

        scoring = score_listing(
            listing,
            profile
        )

        scored_listings.append({
            "listing": listing,
            "scoring": scoring
        })

    # 5. Sort listings by score
    scored_listings.sort(
        key=lambda item: item["scoring"]["score"],
        reverse=True
    )

    print("\nRANKED LISTINGS")
    print("================")

    for rank, item in enumerate(
        scored_listings,
        start=1
    ):

        listing = item["listing"]
        scoring = item["scoring"]

        print(f"\n#{rank} - {listing['title']}")
        print(f"Price: {listing['price']} TL")
        print(f"District: {listing['district']}")
        print(f"Score: {scoring['score']}/100")
        print(f"Data coverage: {scoring['coverage']}%")

        print("\nScore Breakdown:")

        for criterion, value in scoring["breakdown"].items():

            if value is None:
                print(f"{criterion}: N/A")
            else:
                print(f"{criterion}: {value:.2f}")

        print("--------------------")

    # 6. Process email notifications
    process_notifications(scored_listings)

    print("\nSYSTEM COMPLETED")
    print("================")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
