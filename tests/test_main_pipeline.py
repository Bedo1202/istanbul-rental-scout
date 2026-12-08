
import io
import json
import shutil
import smtplib
import sys
from pathlib import Path

import pytest

import main
from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector
from database import db_manager
from pipeline.ingestion import SourceConfig


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pipeline_env(tmp_path, monkeypatch):
    """
    Run main() against a temporary database and temporary copies
    of the sample files. Any attempt to send email fails the test.
    """

    test_db_path = tmp_path / "pipeline_test.db"
    monkeypatch.setattr(db_manager, "DB_PATH", test_db_path)

    json_path = tmp_path / "sample_listings.json"
    csv_path = tmp_path / "sample_listings.csv"

    shutil.copy(PROJECT_ROOT / "data" / "sample_listings.json", json_path)
    shutil.copy(PROJECT_ROOT / "data" / "sample_listings.csv", csv_path)

    monkeypatch.setattr(main, "DATA_SOURCES", [
        SourceConfig("json_import", JSONCollector, json_path),
        SourceConfig("csv_import", CSVCollector, csv_path)
    ])

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen in dry run.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    # The sample listings include Kadikoy: keep it searched here, whatever
    # districts the live profile has.
    load_profile = main.load_search_profile

    def sample_profile():
        profile = load_profile()
        profile["locations"] = list(profile["locations"]) + ["Kadikoy"]
        return profile

    monkeypatch.setattr(main, "load_search_profile", sample_profile)

    return {
        "db_path": test_db_path,
        "json_path": json_path,
        "csv_path": csv_path
    }


def notification_log_count():

    connection = db_manager.get_connection()

    try:
        return connection.execute(
            "SELECT COUNT(*) FROM notification_log"
        ).fetchone()[0]

    finally:
        connection.close()


def test_main_runs_full_pipeline(pipeline_env, capsys):

    main.main()

    output = capsys.readouterr().out
    listings = db_manager.get_all_listings()

    assert len(listings) == 4
    assert "INGESTION" in output
    assert str(pipeline_env["db_path"]) in output
    assert "Inserted: 2" in output
    assert "Total listings: 4" in output
    assert "MATCH: 4" in output
    assert "RANKED LISTINGS" in output
    assert "DRY RUN MODE" in output
    assert "Email sending is disabled." in output
    assert "SYSTEM COMPLETED" in output


def test_main_dry_run_does_not_mark_notified(pipeline_env):

    main.main()

    assert notification_log_count() == 0


def test_main_second_run_creates_no_duplicates(pipeline_env, capsys):

    main.main()
    main.main()

    output = capsys.readouterr().out

    assert len(db_manager.get_all_listings()) == 4
    assert "Unchanged: 2" in output


def test_main_survives_invalid_records(pipeline_env, capsys):

    records = json.loads(
        pipeline_env["json_path"].read_text(encoding="utf-8")
    )
    records.append({"ilan_no": "BROKEN1", "fiyat": "-100"})

    pipeline_env["json_path"].write_text(
        json.dumps(records), encoding="utf-8"
    )

    main.main()

    output = capsys.readouterr().out

    assert len(db_manager.get_all_listings()) == 4
    assert "Invalid: 1" in output
    assert "id: BROKEN1" in output
    assert "SYSTEM COMPLETED" in output


def test_main_continues_when_all_sources_fail(
    pipeline_env, capsys, monkeypatch, tmp_path
):

    monkeypatch.setattr(main, "DATA_SOURCES", [
        SourceConfig("json_import", JSONCollector, tmp_path / "none.json"),
        SourceConfig("csv_import", CSVCollector, tmp_path / "none.csv")
    ])

    main.main()

    output = capsys.readouterr().out

    assert "WARNING: All sources failed." in output
    assert "Total listings: 0" in output
    assert "No new listings to notify." in output
    assert "SYSTEM COMPLETED" in output


# Console encoding (C3 regression)

def cp1254_stream():
    """Simulates redirected stdout on a Turkish Windows system."""

    return io.TextIOWrapper(io.BytesIO(), encoding="cp1254")


def test_cp1254_stream_cannot_encode_source_characters():
    """Negative control: proves the regression test below is meaningful."""

    stream = cp1254_stream()

    with pytest.raises(UnicodeEncodeError):
        stream.write("25.000 ₺ 🏠")
        stream.flush()


def test_main_survives_unencodable_output(pipeline_env, monkeypatch):

    records = json.loads(
        pipeline_env["json_path"].read_text(encoding="utf-8")
    )

    # Valid listing with an emoji title: printed in the ranking.
    records[0]["baslik"] = "Kadikoy 2+1 🏠"

    # Invalid price with "₺": printed in the ingestion error report.
    records.append({
        "ilan_no": "ENC1",
        "baslik": "t",
        "fiyat": "25.000 ₺ civarı",
        "ilce": "Kadikoy",
        "oda_sayisi": "2+1",
        "url": "u"
    })

    pipeline_env["json_path"].write_text(
        json.dumps(records), encoding="utf-8"
    )

    stream = cp1254_stream()
    monkeypatch.setattr(sys, "stdout", stream)

    main.main()

    stream.flush()
    output = stream.buffer.getvalue().decode("cp1254")

    assert "Kadikoy 2+1 ?" in output
    assert "id: ENC1" in output
    assert "DRY RUN MODE" in output
    assert "SYSTEM COMPLETED" in output
    assert len(db_manager.get_all_listings()) == 4


def test_configure_console_tolerates_streams_without_reconfigure(
    monkeypatch
):

    class PlainStream:
        def __init__(self):
            self.parts = []

        def write(self, text):
            self.parts.append(text)

        def flush(self):
            pass

    for stream in (io.StringIO(), PlainStream()):
        monkeypatch.setattr(sys, "stdout", stream)

        main.configure_console()

        print("ok")

        assert sys.stdout is stream


def test_configure_console_sets_replace_error_handler(monkeypatch):

    stream = cp1254_stream()
    monkeypatch.setattr(sys, "stdout", stream)

    main.configure_console()

    assert stream.errors == "replace"
    assert stream.encoding == "cp1254"


def test_main_returns_success_exit_code(pipeline_env):

    assert main.main() == 0


# Terminal control characters (C7 regression)
#
# Before the fix, record IDs and error messages from source files were
# printed as-is, so a value like "\x1b[2J" could clear or recolour the
# user's terminal.

@pytest.mark.parametrize("value, expected", [
    ("TEST1001", "TEST1001"),
    ("Üsküdar 2+1 🏠", "Üsküdar 2+1 🏠"),
    ("\x1b[31mRED\x1b[0m", "?[31mRED?[0m"),
    ("line1\nline2\r", "line1?line2?"),
    ("tab\there\x00", "tab?here?"),
    (12345, "12345")
])
def test_safe_text_replaces_control_characters(value, expected):

    assert main.safe_text(value) == expected


def test_safe_text_truncates_long_values():

    result = main.safe_text("x" * 500)

    assert result == "x" * main.MAX_TEXT_SHOWN + "..."


def test_main_output_contains_no_control_characters(pipeline_env, capsys):

    records = json.loads(
        pipeline_env["json_path"].read_text(encoding="utf-8")
    )
    records.append({
        "ilan_no": "\x1b[2JEVIL\x1b]0;title\x07",
        "fiyat": "-1"
    })

    pipeline_env["json_path"].write_text(
        json.dumps(records), encoding="utf-8"
    )

    main.main()

    output = capsys.readouterr().out

    assert "?[2JEVIL" in output
    assert "\x1b" not in output
    assert "\x07" not in output
