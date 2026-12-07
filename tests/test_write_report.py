import smtplib
from datetime import datetime

import pytest

import main
from database import db_manager
from models.listing import Listing


@pytest.fixture
def env(tmp_path, monkeypatch):

    profile = {
        "rooms": "2+1",
        "furnished": True,
        "furnished_required": False,
        "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000},
        "locations": ["Pendik"],
        "transport": {"maximum_walking_minutes": 15},
        "scoring": {"price": 35, "location": 30, "transport": 20,
                    "building": 10, "listing_quality": 5, "furnished": 15}
    }

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "report_test.db")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(main, "load_search_profile", lambda: profile)

    def forbidden(*args, **kwargs):
        raise AssertionError("Email must never be sent.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    db_manager.initialize_database()

    return tmp_path / "reports"


def save(listing_id, metro=5, price=33000):
    db_manager.save_listing(Listing(
        source="emlakjet",
        source_listing_id=listing_id,
        title=f"Pendik 2+1 Daire {listing_id}",
        price=price,
        district="Pendik",
        neighborhood="Kurtköy",
        room_type="2+1",
        furnished=True,
        building_age=5,
        metro_walking_minutes=metro,
        listing_url=f"https://example.com/{listing_id}"
    ))


def notified_count():
    connection = db_manager.get_connection()
    try:
        return connection.execute(
            "SELECT COUNT(*) FROM notification_log"
        ).fetchone()[0]
    finally:
        connection.close()


def test_report_file_is_written_and_listings_marked(env, capsys):

    save("1")
    save("2", metro=None)

    assert main.main(["--write-report"]) == 0

    output = capsys.readouterr().out
    [report] = list(env.glob("rapor-*.txt"))
    text = report.read_text(encoding="utf-8-sig")

    assert text.splitlines()[0] == (
        "1 new matching listings, 1 new listings to check"
    )
    assert "Pendik 2+1 Daire 1" in text
    assert "Pendik 2+1 Daire 2" in text
    assert f"Report written: {report}" in output
    assert "REPORT_SUMMARY: 1 new matching listings" in output
    assert notified_count() == 2


def test_report_file_is_readable_in_notepad(env):

    save("1")

    main.main(["--write-report"])

    [report] = list(env.glob("rapor-*.txt"))

    assert report.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "Kurtköy" in report.read_text(encoding="utf-8-sig")


def test_reported_listings_are_not_reported_again(env, capsys):

    save("1")
    assert main.main(["--write-report"]) == 0

    assert main.main(["--write-report"]) == 0

    output = capsys.readouterr().out

    assert len(list(env.glob("rapor-*.txt"))) == 1
    assert output.count("No new listings to notify.") == 1


def test_only_new_listings_reach_the_next_report(env, monkeypatch):

    save("1")
    main.main(["--write-report"])

    save("2")
    main.main(["--write-report"])

    texts = [
        path.read_text(encoding="utf-8-sig")
        for path in env.glob("rapor-*.txt")
    ]
    assert len(texts) == 2

    # Each listing appears in exactly one report.
    assert sum("Pendik 2+1 Daire 1" in text for text in texts) == 1
    assert sum("Pendik 2+1 Daire 2" in text for text in texts) == 1


def test_no_file_without_new_listings(env):

    assert main.main(["--write-report"]) == 0

    # No report; only the panel (always refreshed) is written.
    assert [p.name for p in env.iterdir()] == ["panel.html"]


def test_failed_write_does_not_mark_listings(env, monkeypatch):

    save("1")

    def broken(report, html_report=None, now=None):
        raise OSError("disk full")

    monkeypatch.setattr(main, "write_report_file", broken)

    with pytest.raises(OSError):
        main.main(["--write-report"])

    assert notified_count() == 0


def test_default_run_still_prints_and_marks_nothing(env, capsys):

    save("1")

    assert main.main() == 0

    output = capsys.readouterr().out

    assert "DRY RUN MODE" in output
    assert "GENERATED REPORT" in output
    assert not env.exists()
    assert notified_count() == 0


def test_write_report_refuses_sample_data(env, capsys):

    assert main.main(["--use-sample-data", "--write-report"]) == 2
    assert "cannot be combined" in capsys.readouterr().out


def test_write_report_file_never_overwrites(env):

    now = datetime(2026, 12, 8, 20, 0, 0)

    first = main.write_report_file("a", now=now)
    second = main.write_report_file("b", now=now)
    third = main.write_report_file("c", now=now)

    assert first.name == "rapor-2026-12-08-200000.txt"
    assert second.name == "rapor-2026-12-08-200000-2.txt"
    assert third.name == "rapor-2026-12-08-200000-3.txt"
    assert first.read_text(encoding="utf-8-sig") == "a"
    assert not list(env.glob("*.part"))


def test_guard_redirects_reports_dir():

    assert "guard_reports" in str(main.REPORTS_DIR)
