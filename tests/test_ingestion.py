
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector
from database import db_manager
from pipeline.ingestion import (
    SourceConfig,
    ingest_records,
    ingest_source,
    run_ingestion
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JSON = PROJECT_ROOT / "data" / "sample_listings.json"
SAMPLE_CSV = PROJECT_ROOT / "data" / "sample_listings.csv"


@pytest.fixture
def test_database(tmp_path, monkeypatch):

    test_db_path = tmp_path / "ingestion_test.db"

    monkeypatch.setattr(db_manager, "DB_PATH", test_db_path)

    db_manager.initialize_database()

    return test_db_path


@pytest.fixture
def sample_sources(tmp_path):
    """Copies of the sample files, so tests never depend on data/ state."""

    json_path = tmp_path / "sample_listings.json"
    csv_path = tmp_path / "sample_listings.csv"

    shutil.copy(SAMPLE_JSON, json_path)
    shutil.copy(SAMPLE_CSV, csv_path)

    return [
        SourceConfig("json_import", JSONCollector, json_path),
        SourceConfig("csv_import", CSVCollector, csv_path)
    ]


def make_record(listing_id, price="25000"):

    return {
        "ilan_no": listing_id,
        "baslik": f"Test {listing_id}",
        "fiyat": price,
        "ilce": "Kadikoy",
        "oda_sayisi": "2+1",
        "esyali": "Evet",
        "url": f"https://example.com/{listing_id}",
        "metro_distance": 5
    }


# 1. Sample data ingestion

def test_sample_sources_are_ingested(test_database, sample_sources):

    summary = run_ingestion(sample_sources)

    listings = db_manager.get_all_listings()

    assert summary["totals"]["inserted"] == 4
    assert summary["failed_sources"] == 0
    assert len(listings) == 4
    assert {item["source"] for item in listings} == {
        "json_import", "csv_import"
    }


# 2. Idempotency / duplicate prevention

def test_second_run_creates_no_duplicates(test_database, sample_sources):

    run_ingestion(sample_sources)

    summary = run_ingestion(sample_sources)

    assert summary["totals"]["inserted"] == 0
    assert summary["totals"]["unchanged"] == 4
    assert len(db_manager.get_all_listings()) == 4


def test_duplicate_within_batch_creates_one_row(test_database):

    result = ingest_records(
        [make_record("D1"), make_record("D1")],
        "json_import"
    )

    assert result["counts"]["inserted"] == 1
    assert result["counts"]["unchanged"] == 1
    assert len(db_manager.get_all_listings()) == 1


def test_same_id_in_different_sources_creates_two_rows(test_database):
    """Documents current behaviour: dedup key is (source, id)."""

    ingest_records([make_record("X1")], "json_import")
    ingest_records([make_record("X1")], "csv_import")

    assert len(db_manager.get_all_listings()) == 2


# 3. Price updates

def test_price_change_is_recorded(test_database):

    ingest_records([make_record("P1", "25000")], "json_import")

    result = ingest_records([make_record("P1", "24000")], "json_import")

    listing = db_manager.get_all_listings()[0]
    history = db_manager.get_price_history(listing["id"])

    assert result["counts"]["price_updated"] == 1
    assert listing["price"] == 24000
    assert [row["price"] for row in history] == [25000, 24000]


# 4. Record-level error isolation

def test_invalid_record_does_not_stop_batch(test_database):

    invalid = make_record("BAD1")
    del invalid["fiyat"]

    result = ingest_records(
        [make_record("OK1"), invalid, make_record("OK2")],
        "json_import"
    )

    assert result["counts"]["inserted"] == 2
    assert result["counts"]["invalid"] == 1
    assert len(db_manager.get_all_listings()) == 2

    error = result["errors"][0]

    assert error["index"] == 1
    assert error["record_id"] == "BAD1"
    assert error["stage"] == "normalize"
    assert error["error_type"] == "ValueError"


def test_non_mapping_record_is_reported(test_database):

    result = ingest_records(
        ["not a record", make_record("OK1")],
        "json_import"
    )

    assert result["counts"]["invalid"] == 1
    assert result["counts"]["inserted"] == 1
    assert result["errors"][0]["record_id"] is None


def test_error_report_does_not_expose_raw_record(test_database):

    invalid = make_record("SECRET1")
    invalid["fiyat"] = None
    invalid["baslik"] = "PRIVATE_TITLE_TEXT"

    result = ingest_records([invalid], "json_import")

    error = result["errors"][0]

    assert set(error) == {
        "index", "record_id", "stage", "error_type", "message"
    }
    assert "PRIVATE_TITLE_TEXT" not in str(error)


def test_database_error_is_isolated(test_database, monkeypatch):

    original_save = db_manager.save_listing

    def flaky_save(listing):
        if listing.source_listing_id == "FAIL1":
            raise sqlite3.OperationalError("database is locked")
        return original_save(listing)

    monkeypatch.setattr(db_manager, "save_listing", flaky_save)

    result = ingest_records(
        [make_record("FAIL1"), make_record("OK1")],
        "json_import"
    )

    assert result["counts"]["failed"] == 1
    assert result["counts"]["inserted"] == 1
    assert result["errors"][0]["stage"] == "save"
    assert result["errors"][0]["error_type"] == "OperationalError"


def test_unparseable_metro_distance_goes_to_review(test_database):

    from analysis.filter_engine import filter_listings

    record = make_record("M1")
    record["metro_distance"] = "8 dk"

    result = ingest_records([record], "json_import")

    listing = db_manager.get_all_listings()[0]

    profile = {
        "budget": {"min": 20000, "max": 30000},
        "locations": ["Kadikoy"],
        "rooms": "2+1",
        "furnished": True,
        "transport": {"maximum_walking_minutes": 15}
    }

    filtered = filter_listings([listing], profile)

    assert result["counts"]["inserted"] == 1
    assert listing["metro_walking_minutes"] is None
    assert len(filtered["REVIEW"]) == 1


def test_malformed_price_is_reported_not_stored(test_database):

    record = make_record("PRICE1", "27.500,50 TL")

    result = ingest_records([record], "json_import")

    assert result["counts"]["invalid"] == 1
    assert result["errors"][0]["record_id"] == "PRICE1"
    assert "Invalid price" in result["errors"][0]["message"]
    assert db_manager.get_all_listings() == []


# 4a. Numeric overflow (C1 regression)

@pytest.mark.parametrize("overrides, expected_counts", [
    ({"fiyat": "99999999999999999999"}, {"inserted": 2, "invalid": 1}),
    ({"fiyat": 1e20}, {"inserted": 2, "invalid": 1}),
    ({"bina_yasi": "99999999999999999999"}, {"inserted": 3, "invalid": 0}),
    ({"metro_distance": 10 ** 20}, {"inserted": 3, "invalid": 0})
])
def test_huge_numbers_do_not_crash_batch(
    test_database, overrides, expected_counts
):

    huge = make_record("HUGE1")
    huge.update(overrides)

    result = ingest_records(
        [make_record("OK1"), huge, make_record("OK2")],
        "json_import"
    )

    assert result["counts"]["inserted"] == expected_counts["inserted"]
    assert result["counts"]["invalid"] == expected_counts["invalid"]
    assert result["counts"]["failed"] == 0
    assert len(db_manager.get_all_listings()) == expected_counts["inserted"]


def test_overflow_error_at_save_is_isolated(test_database, monkeypatch):
    """Backstop: OverflowError is not a sqlite3.Error subclass."""

    original_save = db_manager.save_listing

    def overflowing_save(listing):
        if listing.source_listing_id == "OVER1":
            raise OverflowError(
                "Python int too large to convert to SQLite INTEGER"
            )
        return original_save(listing)

    monkeypatch.setattr(db_manager, "save_listing", overflowing_save)

    result = ingest_records(
        [make_record("OVER1"), make_record("OK1")],
        "json_import"
    )

    assert result["counts"]["failed"] == 1
    assert result["counts"]["inserted"] == 1
    assert result["errors"][0]["stage"] == "save"
    assert result["errors"][0]["error_type"] == "OverflowError"


def test_sqlite_really_overflows_beyond_int64(test_database):
    """Documents why the normalizer bounds and the backstop exist."""

    from types import SimpleNamespace

    listing = SimpleNamespace(
        source="json_import",
        source_listing_id="RAW1",
        title="t",
        price=10 ** 20,
        district="Kadikoy",
        neighborhood=None,
        room_type="2+1",
        furnished=True,
        building_age=None,
        metro_walking_minutes=None,
        listing_url="u"
    )

    with pytest.raises(OverflowError):
        db_manager.save_listing(listing)

    assert db_manager.get_all_listings() == []


# 5. Source-level error isolation

def test_missing_source_does_not_stop_other_sources(
    test_database, sample_sources, tmp_path
):

    sources = [
        SourceConfig("json_import", JSONCollector, tmp_path / "missing.json"),
        sample_sources[1]
    ]

    summary = run_ingestion(sources)

    failed = summary["sources"][0]

    assert failed["status"] == "failed"
    assert failed["source_error"]["error_type"] == "FileNotFoundError"
    assert summary["sources"][1]["status"] == "ok"
    assert summary["totals"]["inserted"] == 2
    assert summary["failed_sources"] == 1


def test_malformed_json_source_is_reported(test_database, tmp_path):

    path = tmp_path / "broken.json"
    path.write_text("[{broken", encoding="utf-8")

    summary = ingest_source(
        SourceConfig("json_import", JSONCollector, path)
    )

    assert summary["status"] == "failed"
    assert summary["source_error"]["error_type"] == "JSONDecodeError"
    assert summary["file"] == "broken.json"


def test_run_ingestion_initializes_fresh_database(tmp_path, monkeypatch):

    fresh_db = tmp_path / "fresh.db"
    monkeypatch.setattr(db_manager, "DB_PATH", fresh_db)

    summary = run_ingestion([])

    assert fresh_db.exists()
    assert summary["totals"]["inserted"] == 0
    assert db_manager.get_all_listings() == []


# 6. Autouse guard

def test_autouse_guard_redirects_database(tmp_path):
    """
    Without requesting any database fixture, a test must not be able to
    reach the default database (C8: the previous version only compared
    the fixture with itself, which proved nothing).
    """

    import os

    default_path = db_manager.DEFAULT_DB_PATH

    # Stat only (read-only): never open the default database here.
    default_before = (
        default_path.stat().st_mtime_ns if default_path.exists() else None
    )

    assert db_manager.DB_PATH != default_path
    assert db_manager.DB_PATH.is_relative_to(tmp_path)
    assert "RENTAL_SCOUT_DB_PATH" not in os.environ

    # A real database operation lands in the temporary directory.
    db_manager.initialize_database()

    assert db_manager.DB_PATH.exists()
    assert db_manager.DB_PATH.is_relative_to(tmp_path)

    default_after = (
        default_path.stat().st_mtime_ns if default_path.exists() else None
    )

    assert default_after == default_before


def test_autouse_guard_ignores_environment_override(tmp_path):
    """The guard runs after env setup, so an exported variable is ignored."""

    assert db_manager.DB_PATH.is_relative_to(tmp_path)
    assert db_manager.DB_PATH.name == "guard_rental_scout.db"


# 7. Non-scalar values are invalid data, not database failures (C4)

def test_non_scalar_values_are_reported_as_invalid(test_database):

    bad_title = make_record("T1")
    bad_title["baslik"] = {"x": 1}

    list_neighborhood = make_record("N1")
    list_neighborhood["mahalle"] = ["Moda"]

    result = ingest_records(
        [bad_title, list_neighborhood, make_record("OK1")],
        "json_import"
    )

    assert result["counts"]["invalid"] == 1
    assert result["counts"]["failed"] == 0
    assert result["counts"]["inserted"] == 2
    assert result["errors"][0]["stage"] == "normalize"
    assert result["errors"][0]["record_id"] == "T1"

    saved = {
        row["source_listing_id"]: row
        for row in db_manager.get_all_listings()
    }

    assert saved["N1"]["neighborhood"] is None


# 8. ID type drift does not create duplicates (C6)

def test_integer_and_float_ids_are_the_same_listing(test_database):

    first = ingest_records([make_record(1001)], "json_import")
    second = ingest_records([make_record(1001.0)], "json_import")
    third = ingest_records([make_record("1001")], "json_import")

    assert first["counts"]["inserted"] == 1
    # Same listing: no new row. (The title "Test 1001.0" differs, so the
    # second record updates the stored details.)
    assert second["counts"]["inserted"] == 0
    assert second["counts"]["details_updated"] == 1
    assert third["counts"]["inserted"] == 0
    assert len(db_manager.get_all_listings()) == 1
