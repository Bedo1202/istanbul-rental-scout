
import pytest

import smtplib
import tempfile
import urllib.request
from pathlib import Path

import main
from scrapers import polite_fetcher
from database import db_manager


def pytest_configure(config):
    """
    Before any fixture (also module- or session-scoped ones) can run:
    point the database away from the live file for the whole session.
    The per-test guard below then gives each test its own file.
    """

    session_dir = Path(tempfile.mkdtemp(prefix="rental_scout_tests_"))
    db_manager.DB_PATH = session_dir / "session_guard.db"


@pytest.fixture(autouse=True)
def isolate_database(tmp_path, monkeypatch):
    """
    Safety guard: never let a test touch the live database.

    Every test gets a temporary database path by default. Tests that
    define their own database fixture may monkeypatch DB_PATH again;
    the later patch wins and pytest restores the original afterwards.
    """

    monkeypatch.delenv("RENTAL_SCOUT_DB_PATH", raising=False)

    guard_path = tmp_path / "guard_rental_scout.db"

    monkeypatch.setattr(db_manager, "DB_PATH", guard_path)

    # Never read or move the user's real import files.
    monkeypatch.setattr(main, "IMPORTS_DIR", tmp_path / "guard_imports")
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "guard_reports")

    # Never send a request to a real website.
    def no_network(url, user_agent, timeout=20):
        raise AssertionError(f"Tests must not access the network: {url}")

    monkeypatch.setattr(polite_fetcher, "urllib_transport", no_network)

    # Also for code that calls urllib directly (e.g. the station update).
    def no_urlopen(*args, **kwargs):
        raise AssertionError("Tests must not access the network.")

    monkeypatch.setattr(urllib.request, "urlopen", no_urlopen)

    # Never connect to a real mail server.
    def no_smtp(*args, **kwargs):
        raise AssertionError("Tests must not connect to an SMTP server.")

    monkeypatch.setattr(smtplib, "SMTP", no_smtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", no_smtp)

    return guard_path
