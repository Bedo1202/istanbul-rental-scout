
import pytest

import main
from database import db_manager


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

    return guard_path
