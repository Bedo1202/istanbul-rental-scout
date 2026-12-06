
"""
Ingestion pipeline: collect raw records, normalize them and persist them.

Failures are isolated at two levels:
- Source level: a missing or malformed file is reported and skipped,
  other sources are still ingested.
- Record level: an invalid record is reported and skipped,
  the rest of the batch is still ingested.

Error reports only contain the record index, the record identifier
(if available) and the error message, never the full raw record.
"""

import csv
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from collectors.base_collector import BaseCollector
from database import db_manager
from processing.normalizer import normalize_listing


# Alternative field names that may contain the listing identifier.
# Kept in line with normalizer.normalize_listing.
ID_FIELDS = ("source_listing_id", "listing_id", "id", "ilan_no")

SAVE_RESULTS = ("inserted", "price_updated", "unchanged")

COUNTER_KEYS = SAVE_RESULTS + ("invalid", "failed")


@dataclass(frozen=True)
class SourceConfig:
    """Describes one data source to ingest."""

    source: str
    collector_class: type[BaseCollector]
    file_path: Path


def _empty_counts():
    return {key: 0 for key in COUNTER_KEYS}


def _record_id(raw_data):
    """Return the record identifier for error reports, if available."""

    if not isinstance(raw_data, dict):
        return None

    for key in ID_FIELDS:
        value = raw_data.get(key)

        if value is not None and str(value).strip() != "":
            return str(value).strip()

    return None


def _error(index, raw_data, stage, error):
    return {
        "index": index,
        "record_id": _record_id(raw_data),
        "stage": stage,
        "error_type": type(error).__name__,
        "message": str(error)
    }


def ingest_records(raw_records, source):
    """
    Normalize and save each raw record.

    Returns a dictionary with result counters and a list of
    structured errors for records that were skipped.
    """

    counts = _empty_counts()
    errors = []

    for index, raw_data in enumerate(raw_records):

        if not isinstance(raw_data, dict):
            counts["invalid"] += 1
            errors.append(_error(
                index,
                raw_data,
                "normalize",
                TypeError("Record is not a mapping.")
            ))
            continue

        try:
            listing = normalize_listing(raw_data, source=source)

        except (ValueError, TypeError) as error:
            counts["invalid"] += 1
            errors.append(_error(index, raw_data, "normalize", error))
            continue

        try:
            result = db_manager.save_listing(listing)

        except (sqlite3.Error, OverflowError) as error:
            # OverflowError: integer outside SQLite's 64-bit range.
            # The normalizer bounds prevent this; this is a backstop so
            # one record can never crash the whole batch.
            counts["failed"] += 1
            errors.append(_error(index, raw_data, "save", error))
            continue

        counts[result] += 1

    return {
        "counts": counts,
        "errors": errors
    }


def ingest_source(config):
    """
    Collect and ingest one source.

    File-level problems (missing file, malformed content) mark the
    source as failed instead of raising.
    """

    summary = {
        "source": config.source,
        "file": Path(config.file_path).name,
        "status": "ok",
        "records": 0,
        "counts": _empty_counts(),
        "errors": [],
        "source_error": None
    }

    try:
        collector = config.collector_class(config.file_path)
        raw_records = collector.collect()

    except (OSError, ValueError, csv.Error) as error:
        # OSError covers FileNotFoundError and permission problems.
        # ValueError covers JSONDecodeError, UnicodeDecodeError and
        # the collectors' own structural validation errors.
        summary["status"] = "failed"
        summary["source_error"] = {
            "error_type": type(error).__name__,
            "message": str(error)
        }
        return summary

    summary["records"] = len(raw_records)

    result = ingest_records(raw_records, config.source)

    summary["counts"] = result["counts"]
    summary["errors"] = result["errors"]

    return summary


def run_ingestion(sources):
    """
    Initialize the database and ingest all configured sources.

    A database initialization failure is fatal and is raised.
    """

    db_manager.initialize_database()

    source_summaries = []
    totals = _empty_counts()

    for config in sources:

        summary = ingest_source(config)
        source_summaries.append(summary)

        for key in COUNTER_KEYS:
            totals[key] += summary["counts"][key]

    return {
        "sources": source_summaries,
        "totals": totals,
        "failed_sources": sum(
            1 for item in source_summaries
            if item["status"] == "failed"
        )
    }
