
"""
Regression tests for R1: sample data must never reach the default database.

The "default database" is simulated with a temporary file by patching
both db_manager.DEFAULT_DB_PATH and db_manager.DB_PATH, so these tests
never touch the real live database.
"""

import os
import smtplib
import subprocess
import sys
from pathlib import Path

import pytest

import main
from database import db_manager


PROJECT_ROOT = Path(__file__).resolve().parents[1]

SAMPLE_FILES = {
    PROJECT_ROOT / "data" / "sample_listings.json",
    PROJECT_ROOT / "data" / "sample_listings.csv"
}


@pytest.fixture
def fake_default_db(tmp_path, monkeypatch):
    """Make a temporary file play the role of the default database."""

    default_path = tmp_path / "default" / "rental_scout.db"

    monkeypatch.setattr(db_manager, "DEFAULT_DB_PATH", default_path)
    monkeypatch.setattr(db_manager, "DB_PATH", default_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    return default_path


def listing_sources(db_path):

    original = db_manager.DB_PATH
    db_manager.DB_PATH = db_path

    try:
        return [row["source"] for row in db_manager.get_all_listings()]

    finally:
        db_manager.DB_PATH = original


# 1. Configuration

def test_normal_sources_contain_no_sample_files():

    configured = {Path(config.file_path) for config in main.DATA_SOURCES}

    assert configured.isdisjoint(SAMPLE_FILES)


def test_sample_sources_keep_labels_and_files():
    """Changing these labels would duplicate every listing."""

    assert [config.source for config in main.SAMPLE_DATA_SOURCES] == [
        "json_import", "csv_import"
    ]
    assert {
        Path(config.file_path) for config in main.SAMPLE_DATA_SOURCES
    } == SAMPLE_FILES


# 2. Normal execution

def test_normal_execution_does_not_ingest_sample_data(
    fake_default_db, capsys
):

    exit_code = main.main()

    output = capsys.readouterr().out

    assert exit_code == 0
    assert "No data sources configured. Ingestion skipped" in output
    assert "SAMPLE DATA MODE" not in output
    assert "Total listings: 0" in output
    assert listing_sources(fake_default_db) == []


def test_programmatic_call_ignores_process_arguments(
    fake_default_db, monkeypatch
):
    """main() must not pick up sys.argv (e.g. from a test runner)."""

    monkeypatch.setattr(sys, "argv", ["main.py", "--use-sample-data"])

    assert main.main() == 0
    assert listing_sources(fake_default_db) == []


# 3. Sample mode is refused for the default database

def test_sample_flag_is_refused_for_default_database(
    fake_default_db, capsys
):

    exit_code = main.main(["--use-sample-data"])

    output = capsys.readouterr().out

    assert exit_code == 2
    assert "ERROR: --use-sample-data refuses" in output
    assert "INGESTION" not in output

    # Refused before any database access: the file was never created.
    assert not fake_default_db.exists()


def test_sample_flag_is_refused_for_existing_default_database(
    fake_default_db
):

    db_manager.initialize_database()
    before = fake_default_db.read_bytes()

    assert main.main(["--use-sample-data"]) == 2

    assert fake_default_db.read_bytes() == before
    assert listing_sources(fake_default_db) == []


@pytest.mark.parametrize("make_alias", [
    lambda p: p.parent / ".." / p.parent.name / p.name,
    lambda p: Path(os.path.relpath(p))
], ids=["dot-dot", "relative"])
def test_sample_flag_is_refused_for_alias_of_default(
    fake_default_db, monkeypatch, make_alias
):

    monkeypatch.setattr(db_manager, "DB_PATH", make_alias(fake_default_db))

    assert main.main(["--use-sample-data"]) == 2
    assert not fake_default_db.exists()


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Case-insensitive paths are Windows-specific"
)
def test_sample_flag_is_refused_for_case_variant_of_default(
    fake_default_db, monkeypatch
):

    monkeypatch.setattr(
        db_manager, "DB_PATH", Path(str(fake_default_db).upper())
    )

    assert main.main(["--use-sample-data"]) == 2
    assert not fake_default_db.exists()


# 4. Sample mode with a separate database

def test_sample_flag_with_separate_database_ingests_samples(
    fake_default_db, tmp_path, monkeypatch, capsys
):

    scratch_db = tmp_path / "scratch.db"
    monkeypatch.setattr(db_manager, "DB_PATH", scratch_db)

    exit_code = main.main(["--use-sample-data"])

    output = capsys.readouterr().out

    assert exit_code == 0
    assert "SAMPLE DATA MODE" in output
    assert "DRY RUN MODE" in output
    assert sorted(listing_sources(scratch_db)) == [
        "csv_import", "csv_import", "json_import", "json_import"
    ]
    assert not fake_default_db.exists()


# 5. Command-line entry point

def test_cli_sample_mode_uses_database_from_environment(tmp_path):
    """
    Runs the real entry point. RENTAL_SCOUT_DB_PATH points to a temporary
    file; even if the override failed, the default-database guard would
    refuse with exit code 2 before any database access.
    """

    scratch_db = tmp_path / "cli_scratch.db"

    env = dict(os.environ)
    env["RENTAL_SCOUT_DB_PATH"] = str(scratch_db)
    env["PYTHONIOENCODING"] = "utf-8"

    result = subprocess.run(
        [sys.executable, "src/main.py", "--use-sample-data"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "SAMPLE DATA MODE" in result.stdout
    assert "DRY RUN MODE" in result.stdout
    assert len(listing_sources(scratch_db)) == 4


def test_cli_rejects_unknown_arguments():
    """argparse exits before any database access."""

    result = subprocess.run(
        [sys.executable, "src/main.py", "--unknown-flag"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True
    )

    assert result.returncode == 2
    assert "unrecognized arguments" in result.stderr
