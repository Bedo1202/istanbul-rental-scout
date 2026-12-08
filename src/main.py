
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from analysis.filter_engine import filter_listings
from analysis.scoring_engine import score_listing
from analysis.duplicates import collapse_duplicates, duplicate_key
from notifications.panel import write_panel

from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector

from database import db_manager
from database.db_manager import get_all_listings

from pipeline.ingestion import SourceConfig, run_ingestion
from pipeline.imports import (
    archive_file,
    discover_import_sources,
    should_archive
)

from notifications.report_generator import (
    generate_html_report,
    generate_report,
    summary_line
)
from notifications.price_drops import (
    annotate_price_drops,
    find_unreported_drops,
    mark_price_drops_reported
)
from notifications.notification_manager import (
    get_unnotified_listings,
    mark_listings_notified
)
from notifications.email_notifier import send_email


PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Fixed data sources ingested during normal execution, in addition to
# the files waiting in IMPORTS_DIR. Fixed source files are never moved.
DATA_SOURCES = []

# Report files written with --write-report (scheduled runs).
REPORTS_DIR = PROJECT_ROOT / "data" / "reports"

# Manual import inbox: IMPORTS_DIR/<website>/<export>.json or .csv
# See pipeline/imports.py.
IMPORTS_DIR = PROJECT_ROOT / "data" / "imports"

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

    parser.add_argument(
        "--write-report",
        action="store_true",
        help=(
            "Write new listings to a report file in data/reports/ and "
            "mark them as reported, so they are not reported again. "
            "Used by the scheduled daily run."
        )
    )

    parser.add_argument(
        "--send-email",
        action="store_true",
        help=(
            "With --write-report: also email the report (SMTP settings "
            "in .env). Listings are marked as reported only after the "
            "email was sent; on failure they are retried next run."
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


def run_ingestion_stage(sources, warnings=()):
    """Ingest the given sources and print a summary."""

    print("\nINGESTION")
    print("=========")
    print(f"Database: {db_manager.DB_PATH}")

    for warning in warnings:
        print(f"WARNING: {safe_text(warning)}")

    if not sources:
        print(
            "No files to import. Ingestion skipped; "
            "continuing with existing database listings.\n"
            "To import listings, put exported .json or .csv files in "
            "data/imports/<website>/ (for example data/imports/emlakjet/).\n"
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


def archive_imports(sources, summary, import_sources):
    """
    Move successfully ingested import files to their processed folder.

    A file that is kept stays in the inbox and is retried next run;
    listings that were already saved are not duplicated on retry.
    """

    if not import_sources:
        return

    print("\nIMPORT FILES")
    print("============")

    for config, item in zip(sources, summary["sources"]):

        if config not in import_sources:
            continue

        name = (
            f"[{config.source}] "
            f"{safe_text(Path(config.file_path).name)}"
        )

        if not should_archive(item):
            print(
                f"{name}: kept in inbox "
                f"(not fully imported, will be retried next run)"
            )
            continue

        try:
            archive_file(config.file_path)

        except OSError as error:
            print(
                f"{name}: imported, but could not be moved to "
                f"processed/ ({type(error).__name__}; is it open in "
                f"another program?). It will be read again next run; "
                f"no duplicates are created."
            )
            continue

        print(f"{name}: moved to processed/")


# Listings not seen in any import for this many days are probably
# removed from the site: they are no longer evaluated. A listing seen
# again (e.g. its price fell back into range) is evaluated again.
STALE_AFTER_DAYS = 14

# The only filter reason that still puts a listing in the report's
# "to check" section.
METRO_UNKNOWN_REASON = "Metro distance information missing"


def hide_copies_of_deleted():
    """
    A flat deleted from the panel stays deleted when it is posted again
    under a new listing number: listings that count as the same flat
    (see analysis.duplicates) as a deleted one are deleted too.
    Returns the number of listings deleted this way.
    """

    deleted = {
        duplicate_key(listing)
        for listing in get_all_listings(hidden=True)
    }

    if not deleted:
        return 0

    return db_manager.set_hidden([
        listing["id"] for listing in get_all_listings()
        if duplicate_key(listing) in deleted
    ])


def restore_with_copies(listing_ids):
    """
    Bring deleted listings back together with every deleted copy of the
    same flat; a copy left deleted would delete them again on the next
    load (hide_copies_of_deleted). Returns the number restored.
    """

    wanted = {int(listing_id) for listing_id in listing_ids}
    deleted = get_all_listings(hidden=True)
    keys = {
        duplicate_key(listing) for listing in deleted
        if listing["id"] in wanted
    }

    return db_manager.set_hidden(
        wanted | {
            listing["id"] for listing in deleted
            if duplicate_key(listing) in keys
        },
        hidden=False
    )


def load_listings():
    """
    (active listings, listings deleted from the panel), both only those
    seen within STALE_AFTER_DAYS. Copies of deleted flats are deleted
    first.
    """

    hide_copies_of_deleted()

    return (
        get_all_listings(seen_within_days=STALE_AFTER_DAYS),
        get_all_listings(seen_within_days=STALE_AFTER_DAYS, hidden=True),
    )


def score_items(items, profile):
    """
    Score filter results, sort them best first and show re-posted
    copies of the same flat once.
    """

    scored = [
        {
            "listing": item["listing"],
            "scoring": score_listing(item["listing"], profile)
        }
        for item in items
    ]

    scored.sort(key=lambda item: item["scoring"]["score"], reverse=True)

    return collapse_duplicates(scored)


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



def write_report_file(report, html_report=None, now=None):
    """
    Write the report to REPORTS_DIR and return the text file's path.

    The first line of the text file is a short summary that the daily
    runner shows in the Windows notification. The HTML version (with
    clickable links) is written next to it with the same name.
    """

    now = now or datetime.now()
    folder = Path(REPORTS_DIR)
    folder.mkdir(parents=True, exist_ok=True)

    stem = f"rapor-{now.strftime('%Y-%m-%d-%H%M%S')}"
    target = folder / f"{stem}.txt"
    counter = 2

    # Never overwrite an earlier report written in the same second.
    while target.exists():
        target = folder / f"{stem}-{counter}.txt"
        counter += 1

    if html_report is not None:
        html_target = target.with_suffix(".html")
        html_partial = html_target.with_name(html_target.name + ".part")
        html_partial.write_text(html_report, encoding="utf-8")
        os.replace(html_partial, html_target)

    # The text file is written last: the runner treats it as the
    # signal that the report is complete.
    partial = target.with_name(target.name + ".part")

    # utf-8-sig so Notepad shows Turkish characters correctly.
    partial.write_text(report, encoding="utf-8-sig")
    os.replace(partial, target)

    return target


# Exit code of main() when the report file was written but the email
# could not be sent (the scheduled runner shows a warning).
EXIT_EMAIL_FAILED = 3


def email_report(summary, text_report, html_report):
    """Send the report by email. Returns True if it was sent."""

    try:
        sent = send_email(
            f"Istanbul Rental Scout: {summary}",
            text_report,
            html_report
        )

    except ValueError as error:
        # Missing settings in .env; the message names no secret values.
        print(f"Email not sent: {error}")
        return False

    if not sent:
        print("Email not sent: delivery failed.")

    return bool(sent)


def with_copies(items):
    """The items followed by their collapsed duplicate copies."""

    return list(items) + [
        {"listing": copy}
        for item in items
        for copy in item.get("duplicates", [])
    ]


def process_notifications(
    scored_listings, check_listings=(), write_report=False,
    send=False
):
    """
    Report new listings and price drops.

    Returns "nothing", "dry_run", "written", "emailed" or "email_failed".
    """

    print("\nNOTIFICATION SYSTEM")
    print("===================")

    new_listings = get_unnotified_listings(
        scored_listings
    )
    new_check_listings = get_unnotified_listings(
        list(check_listings)
    )

    # Listings reported on an earlier run whose price dropped since.
    new_ids = {
        item["listing"]["id"]
        for item in new_listings + new_check_listings
    }
    price_drops = find_unreported_drops([
        item for item in list(scored_listings) + list(check_listings)
        if item["listing"]["id"] not in new_ids
    ])

    print(f"New listings: {len(new_listings)}")
    print(f"New listings to check: {len(new_check_listings)}")
    print(f"New price drops: {len(price_drops)}")

    if not new_listings and not new_check_listings and not price_drops:
        print("No new listings to notify.")
        return "nothing"

    report = generate_report(new_listings, new_check_listings, price_drops)

    if write_report:
        summary = summary_line(new_listings, new_check_listings, price_drops)
        html_report = generate_html_report(
            new_listings, new_check_listings, price_drops
        )
        path = write_report_file(f"{summary}\n\n{report}", html_report)

        print(f"Report written: {path}")
        print(f"REPORT_SUMMARY: {summary}")

        if send and not email_report(summary, report, html_report):
            # Not marked: reported (and emailed) again next run.
            print("EMAIL_FAILED: listings will be retried next run.")
            return "email_failed"

        # Only after the files exist (and the email was sent): a failure
        # above leaves everything to be reported again next run.
        # Copies shown as "Also listed as" count as notified too, so a
        # copy is not reported as new if the kept listing disappears.
        mark_listings_notified(with_copies(new_listings + new_check_listings))

        # A new listing that already shows a drop ("was 44000 TL") must
        # not be reported again as a PRICE DROP on the next run.
        mark_price_drops_reported(price_drops + [
            item for item in new_listings + new_check_listings
            if item.get("previous_price") is not None
        ])

        if send:
            print("Email sent.")
            return "emailed"

        return "written"

    # DRY RUN: Do not send emails during testing
    print("\nDRY RUN MODE")
    print("============")
    print("Email sending is disabled.")
    print("\nGENERATED REPORT")
    print("================")
    print(report)

    print("\nNotification integration test completed.")

    return "dry_run"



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

    if args.send_email and not args.write_report:
        print("\nERROR: --send-email requires --write-report.")
        return 2

    if args.use_sample_data and args.write_report:
        print(
            "\nERROR: --write-report cannot be combined with "
            "--use-sample-data (sample listings must not reach the "
            "report folder)."
        )
        return 2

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
        # Sample files are never moved.
        sources = SAMPLE_DATA_SOURCES
        import_sources = []
        warnings = []

    else:
        discovery = discover_import_sources(IMPORTS_DIR)
        import_sources = discovery.sources
        warnings = discovery.warnings
        sources = list(DATA_SOURCES) + import_sources

    # 0. Ingest sources into the database
    summary = run_ingestion_stage(sources, warnings)
    archive_imports(sources, summary, import_sources)

    # 1. Load search profile
    profile = load_search_profile()

    # 2. Retrieve listings from database (those still on the site)
    #    Listings deleted from the panel (and copies of them) are left
    #    out everywhere.
    listings, hidden = load_listings()
    stored = len(get_all_listings())

    print(f"\nTotal listings: {len(listings)}")

    if stored > len(listings):
        print(
            f"Not seen for {STALE_AFTER_DAYS}+ days (probably removed): "
            f"{stored - len(listings)}"
        )

    if hidden:
        print(f"Deleted from the panel (not reported): {len(hidden)}")

    # 3. Filter listings
    results = filter_listings(
        listings,
        profile
    )

    print("\nFILTERING RESULTS")
    print("=================")

    for status, items in results.items():
        print(f"{status}: {len(items)}")

    # 4-5. Score matching listings, and listings that match except for
    #      an unknown metro distance (some sources never provide it)
    scored_listings = annotate_price_drops(
        score_items(results["MATCH"], profile)
    )
    check_listings = annotate_price_drops(score_items(
        [
            item for item in results["REVIEW"]
            if item["reasons"] == [METRO_UNKNOWN_REASON]
        ],
        profile
    ))

    print(f"To check (metro distance unknown): {len(check_listings)}")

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
    outcome = process_notifications(
        scored_listings,
        check_listings,
        write_report=args.write_report,
        send=args.send_email
    )

    # 7. Listing panel (all listings still on the site). After the
    #    report: a panel problem never stops the report or the email.
    if args.write_report:
        try:
            path = write_panel(listings, profile, REPORTS_DIR, hidden)
            print(f"Panel written: {path}")
        except Exception as error:      # noqa: BLE001
            print(f"PANEL_FAILED: {type(error).__name__}: {error}")

    print("\nSYSTEM COMPLETED")
    print("================")

    return EXIT_EMAIL_FAILED if outcome == "email_failed" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
