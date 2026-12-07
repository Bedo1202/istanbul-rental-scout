import json
import os
import smtplib
from datetime import datetime

import pytest

import main
from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector
from database import db_manager
from pipeline.imports import (
    archive_file,
    discover_import_sources,
    should_archive
)


def listing(listing_id, price, **extra):
    record = {
        "ilan_no": listing_id,
        "baslik": f"Kadikoy 2+1 Daire {listing_id}",
        "fiyat": price,
        "ilce": "Kadikoy",
        "oda_sayisi": "2+1",
        "esyali": "Evet",
        "url": f"https://example.com/{listing_id}"
    }
    record.update(extra)
    return record


def write_json(path, records, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records), encoding="utf-8")

    if mtime is not None:
        os.utime(path, (mtime, mtime))

    return path


def summary(status="ok", **counts):
    base = {
        "inserted": 0,
        "price_updated": 0,
        "unchanged": 0,
        "invalid": 0,
        "failed": 0
    }
    base.update(counts)
    return {"status": status, "counts": base}


# ---------------------------------------------------------------------------
# discover_import_sources
# ---------------------------------------------------------------------------

def test_missing_inbox_means_nothing_to_import(tmp_path):

    result = discover_import_sources(tmp_path / "does_not_exist")

    assert result.sources == []
    assert result.warnings == []


def test_folder_name_becomes_source_label(tmp_path):

    write_json(tmp_path / "sahibinden" / "export.json", [])
    (tmp_path / "hepsiemlak").mkdir()
    (tmp_path / "hepsiemlak" / "export.csv").write_text("a\n1\n")

    result = discover_import_sources(tmp_path)

    found = {(s.source, s.collector_class, s.file_path.name)
             for s in result.sources}

    assert found == {
        ("sahibinden", JSONCollector, "export.json"),
        ("hepsiemlak", CSVCollector, "export.csv")
    }


def test_files_are_ordered_oldest_first(tmp_path):

    folder = tmp_path / "sahibinden"
    write_json(folder / "b_new.json", [], mtime=2_000_000_000)
    write_json(folder / "a_old.json", [], mtime=1_000_000_000)

    result = discover_import_sources(tmp_path)

    assert [s.file_path.name for s in result.sources] == [
        "a_old.json", "b_new.json"
    ]


def test_processed_folder_and_other_files_are_ignored(tmp_path):

    folder = tmp_path / "sahibinden"
    write_json(folder / "processed" / "old.json", [])
    (folder / "notes.txt").write_text("hello")
    write_json(folder / "UPPER.JSON", [])

    result = discover_import_sources(tmp_path)

    assert [s.file_path.name for s in result.sources] == ["UPPER.JSON"]


def test_loose_file_in_inbox_root_is_skipped_with_warning(tmp_path):

    write_json(tmp_path / "export.json", [])

    result = discover_import_sources(tmp_path)

    assert result.sources == []
    assert len(result.warnings) == 1
    assert "export.json" in result.warnings[0]


@pytest.mark.parametrize("name", ["Sahibinden", "my site", "_x", "sahibİnden"])
def test_invalid_folder_name_is_skipped_with_warning(tmp_path, name):

    write_json(tmp_path / name / "export.json", [])

    result = discover_import_sources(tmp_path)

    assert result.sources == []
    assert len(result.warnings) == 1


# ---------------------------------------------------------------------------
# should_archive
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("item, expected", [
    (summary(inserted=3), True),
    (summary(unchanged=3), True),
    (summary(price_updated=1, invalid=2), True),
    (summary(status="failed"), False),
    (summary(invalid=5), False),
    (summary(), False),
    (summary(inserted=3, failed=1), False),
])
def test_should_archive(item, expected):

    assert should_archive(item) is expected


# ---------------------------------------------------------------------------
# archive_file
# ---------------------------------------------------------------------------

def test_archive_moves_file_into_processed(tmp_path):

    path = write_json(tmp_path / "export.json", [])

    target = archive_file(path)

    assert not path.exists()
    assert target == tmp_path / "processed" / "export.json"
    assert target.exists()


def test_archive_never_overwrites_existing_file(tmp_path):

    write_json(tmp_path / "processed" / "export.json", ["old"])
    path = write_json(tmp_path / "export.json", ["new"])
    now = datetime(2026, 12, 7, 9, 30, 0)

    first = archive_file(path, now=now)

    write_json(path, ["newer"])
    second = archive_file(path, now=now)

    assert first.name == "export-20261207-093000.json"
    assert second.name == "export-20261207-093000-2.json"
    assert json.loads(
        (tmp_path / "processed" / "export.json").read_text()
    ) == ["old"]


# ---------------------------------------------------------------------------
# main() end to end
# ---------------------------------------------------------------------------

@pytest.fixture
def inbox_env(tmp_path, monkeypatch):

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "inbox_test.db")

    inbox = tmp_path / "imports"
    monkeypatch.setattr(main, "IMPORTS_DIR", inbox)
    monkeypatch.setattr(main, "DATA_SOURCES", [])

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen in dry run.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    return inbox


def db_rows(query):

    connection = db_manager.get_connection()

    try:
        return [tuple(row) for row in connection.execute(query).fetchall()]

    finally:
        connection.close()


def test_import_file_is_ingested_and_moved(inbox_env, capsys):

    path = write_json(inbox_env / "sahibinden" / "dec07.json", [
        listing("5001", "27.500 TL"),
        listing("5002", "24000")
    ])

    assert main.main() == 0

    output = capsys.readouterr().out

    assert "[sahibinden] dec07.json" in output
    assert "Inserted: 2" in output
    assert "moved to processed/" in output
    assert not path.exists()
    assert (inbox_env / "sahibinden" / "processed" / "dec07.json").exists()

    assert db_rows(
        "SELECT source, source_listing_id, price FROM listings "
        "ORDER BY source_listing_id"
    ) == [("sahibinden", "5001", 27500), ("sahibinden", "5002", 24000)]


def test_later_export_updates_price_without_duplicates(inbox_env):

    folder = inbox_env / "sahibinden"

    write_json(folder / "dec07.json", [listing("5001", "27500")])
    assert main.main() == 0

    write_json(folder / "dec08.json", [listing("5001", "26000")])
    assert main.main() == 0

    # Third run: inbox is empty, the old export must not be re-read.
    assert main.main() == 0

    assert db_rows("SELECT COUNT(*), MAX(price) FROM listings") == [
        (1, 26000)
    ]
    assert db_rows(
        "SELECT price FROM price_history ORDER BY id"
    ) == [(27500,), (26000,)]


def test_same_listing_id_on_different_sites_is_two_listings(inbox_env):

    write_json(inbox_env / "sahibinden" / "a.json", [listing("5001", "27500")])
    write_json(inbox_env / "hepsiemlak" / "a.json", [listing("5001", "30000")])

    assert main.main() == 0

    assert db_rows(
        "SELECT source, price FROM listings ORDER BY source"
    ) == [("hepsiemlak", 30000), ("sahibinden", 27500)]


def test_unreadable_file_stays_in_inbox(inbox_env, capsys):

    folder = inbox_env / "sahibinden"
    broken = folder / "broken.json"
    folder.mkdir(parents=True)
    broken.write_text("{not json", encoding="utf-8")
    good = write_json(folder / "good.json", [listing("5001", "27500")])

    assert main.main() == 0

    output = capsys.readouterr().out

    assert broken.exists()
    assert not good.exists()
    assert "broken.json: kept in inbox" in output
    assert db_rows("SELECT COUNT(*) FROM listings") == [(1,)]


def test_file_with_no_valid_records_stays_in_inbox(inbox_env, capsys):

    # Typical mistake: wrong column names in the export.
    path = write_json(inbox_env / "sahibinden" / "wrong.json", [
        {"no": "5001", "title": "x", "cost": "27500"}
    ])

    assert main.main() == 0

    output = capsys.readouterr().out

    assert path.exists()
    assert "Invalid: 1" in output
    assert "wrong.json: kept in inbox" in output


def test_file_that_cannot_be_moved_does_not_stop_the_run(
    inbox_env, monkeypatch, capsys
):

    path = write_json(inbox_env / "sahibinden" / "open.json", [
        listing("5001", "27500")
    ])

    def locked(path, now=None):
        raise PermissionError("file is in use")

    monkeypatch.setattr(main, "archive_file", locked)

    assert main.main() == 0

    output = capsys.readouterr().out

    assert path.exists()
    assert "could not be moved" in output
    assert "SYSTEM COMPLETED" in output

    # Retried next run: no duplicate.
    assert main.main() == 0
    assert db_rows("SELECT COUNT(*) FROM listings") == [(1,)]


def test_warnings_are_printed(inbox_env, capsys):

    write_json(inbox_env / "loose.json", [listing("5001", "27500")])

    assert main.main() == 0

    output = capsys.readouterr().out

    assert "WARNING: loose.json: skipped" in output
    assert "No files to import" in output


def test_sample_mode_ignores_import_inbox(inbox_env):

    path = write_json(inbox_env / "sahibinden" / "dec07.json", [
        listing("5001", "27500")
    ])

    assert main.main(["--use-sample-data"]) == 0

    assert path.exists()
    assert db_rows(
        "SELECT COUNT(*) FROM listings WHERE source = 'sahibinden'"
    ) == [(0,)]


def test_guard_redirects_imports_dir_away_from_project():

    assert main.IMPORTS_DIR != main.PROJECT_ROOT / "data" / "imports"
    assert "guard_imports" in str(main.IMPORTS_DIR)

