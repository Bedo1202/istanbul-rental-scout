
import os
import subprocess
import sys
from pathlib import Path

from database import db_manager


PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DEFAULT = PROJECT_ROOT / "data" / "rental_scout.db"


def test_default_path_is_preserved(monkeypatch):

    monkeypatch.delenv("RENTAL_SCOUT_DB_PATH", raising=False)

    assert db_manager.DEFAULT_DB_PATH == EXPECTED_DEFAULT
    assert db_manager.resolve_db_path() == EXPECTED_DEFAULT


def test_environment_variable_overrides_path(tmp_path, monkeypatch):

    override = tmp_path / "scratch.db"

    monkeypatch.setenv("RENTAL_SCOUT_DB_PATH", str(override))

    assert db_manager.resolve_db_path() == override


def test_blank_environment_variable_uses_default(monkeypatch):

    monkeypatch.setenv("RENTAL_SCOUT_DB_PATH", "   ")

    assert db_manager.resolve_db_path() == EXPECTED_DEFAULT


def _db_path_in_fresh_interpreter(env):
    """Import db_manager in a new process; no database is opened."""

    result = subprocess.run(
        [
            sys.executable, "-c",
            "from database import db_manager; print(db_manager.DB_PATH)"
        ],
        cwd=PROJECT_ROOT,
        env={**env, "PYTHONPATH": str(PROJECT_ROOT / "src")},
        capture_output=True,
        text=True,
        check=True
    )

    return Path(result.stdout.strip())


def test_override_is_applied_at_import(tmp_path):

    override = tmp_path / "import_scratch.db"

    env = dict(os.environ)
    env["RENTAL_SCOUT_DB_PATH"] = str(override)

    assert _db_path_in_fresh_interpreter(env) == override
    assert not override.exists()


def test_default_is_applied_at_import():

    env = dict(os.environ)
    env.pop("RENTAL_SCOUT_DB_PATH", None)

    assert _db_path_in_fresh_interpreter(env) == EXPECTED_DEFAULT
