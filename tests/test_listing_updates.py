"""Stored listings: detail updates, last seen, removed listings, copies."""

import sqlite3

import pytest

import main
from database import db_manager
from notifications.notification_manager import get_unnotified_listings
from processing.normalizer import normalize_listing


def raw(**extra):
    return dict({
        "ilan_no": "1", "baslik": "Daire", "fiyat": 30000,
        "ilce": "Kadıköy", "mahalle": "Moda", "oda_sayisi": "2+1",
        "url": "https://x/1",
    }, **extra)


def save(**extra):
    return db_manager.save_listing(normalize_listing(raw(**extra), "emlakjet"))


def stored():
    [row] = db_manager.get_all_listings()
    return row


@pytest.fixture(autouse=True)
def database():
    db_manager.initialize_database()


# ---------------------------------------------------------------------------
# Detail updates
# ---------------------------------------------------------------------------

def test_changed_details_are_updated():

    save(esyali="Eşyasız", bina_yasi=20)

    status = save(baslik="Daire (eşyalı)", esyali="Eşyalı", bina_yasi=21)

    row = stored()
    assert status == "details_updated"
    assert row["title"] == "Daire (eşyalı)"
    assert row["furnished"] == 1
    assert row["building_age"] == 21


def test_missing_values_do_not_clear_stored_details():

    save(esyali="Eşyalı", bina_yasi=20)

    # A price-only record from a search page carries no details.
    status = save(mahalle=None)

    row = stored()
    assert status == "unchanged"
    assert row["furnished"] == 1
    assert row["building_age"] == 20
    assert row["neighborhood"] == "Moda"


def test_price_and_details_change_together():

    save(esyali="Eşyasız")

    assert save(fiyat=28000, esyali="Eşyalı") == "price_updated"

    row = stored()
    assert row["price"] == 28000
    assert row["furnished"] == 1


def test_same_record_is_unchanged():

    save(esyali="Eşyalı")

    assert save(esyali="Eşyalı") == "unchanged"


def test_furnished_false_is_a_value_not_missing():

    save(esyali="Eşyalı")

    assert save(esyali="Eşyasız") == "details_updated"
    assert stored()["furnished"] == 0


# ---------------------------------------------------------------------------
# Last seen / removed listings
# ---------------------------------------------------------------------------

def set_last_seen(days_ago):
    connection = db_manager.get_connection()
    try:
        connection.execute(
            "UPDATE listings SET last_seen_at = datetime('now', ?)",
            (f"-{days_ago} days",)
        )
        connection.commit()
    finally:
        connection.close()


def test_saving_marks_listing_as_seen():

    save()
    set_last_seen(30)
    assert db_manager.get_all_listings(seen_within_days=14) == []

    save()     # seen again in today's import

    assert len(db_manager.get_all_listings(seen_within_days=14)) == 1


@pytest.mark.parametrize("days_ago, active", [(13, True), (15, False)])
def test_listings_not_seen_recently_are_left_out(days_ago, active):

    save()
    set_last_seen(days_ago)

    assert len(db_manager.get_all_listings(seen_within_days=14)) == int(active)
    assert len(db_manager.get_all_listings()) == 1


def test_old_database_gets_last_seen_from_created_at(tmp_path, monkeypatch):

    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.execute("""
        CREATE TABLE listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL, source_listing_id TEXT NOT NULL,
            title TEXT NOT NULL, price INTEGER NOT NULL,
            district TEXT NOT NULL, neighborhood TEXT,
            room_type TEXT NOT NULL, furnished INTEGER,
            building_age INTEGER, metro_walking_minutes INTEGER,
            listing_url TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source, source_listing_id))
    """)
    connection.execute(
        "INSERT INTO listings (source, source_listing_id, title, price, "
        "district, room_type, listing_url, created_at) VALUES "
        "('emlakjet', '1', 'Daire', 30000, 'Kadıköy', '2+1', 'u', "
        "'2026-01-01 10:00:00')"
    )
    connection.commit()
    connection.close()

    monkeypatch.setattr(db_manager, "DB_PATH", path)
    db_manager.initialize_database()

    row = stored()
    assert row["last_seen_at"] == "2026-01-01 10:00:00"
    assert row["nearest_station"] is None


def test_main_leaves_out_removed_listings(monkeypatch, capsys):

    save(ilan_no="1", metro_walking_minutes=5, esyali="Eşyalı")
    set_last_seen(30)
    save(ilan_no="2", metro_walking_minutes=5, esyali="Eşyalı",
         baslik="Başka daire", url="https://x/2")

    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "load_search_profile", lambda: {
        "rooms": "2+1", "furnished": True, "furnished_required": False,
        "budget": {"min": 20000, "max": 40000},
        "locations": ["Kadikoy"],
        "transport": {"maximum_walking_minutes": 15},
        "scoring": {"price": 35, "location": 30, "transport": 20,
                    "building": 10, "listing_quality": 5, "furnished": 15},
    })

    assert main.main([]) == 0

    output = capsys.readouterr().out
    assert "Total listings: 1" in output
    assert "probably removed): 1" in output
    assert "MATCH: 1" in output


# ---------------------------------------------------------------------------
# Collapsed copies count as notified
# ---------------------------------------------------------------------------

def test_copies_are_marked_notified_with_the_kept_listing(monkeypatch):

    monkeypatch.setattr(main, "email_report", lambda *args: True)
    save(ilan_no="1")
    save(ilan_no="2", url="https://x/2")

    kept = {"listing": {"id": 1, "title": "Daire"},
            "scoring": {"score": 80, "coverage": 100},
            "duplicates": [{"id": 2, "title": "Daire"}]}

    assert main.process_notifications([kept], write_report=True) == "written"

    copy = {"listing": {"id": 2}, "scoring": {"score": 80}}
    assert get_unnotified_listings([copy]) == []


def test_with_copies():

    items = [{"listing": {"id": 1}, "duplicates": [{"id": 2}, {"id": 3}]},
             {"listing": {"id": 4}}]

    assert [i["listing"]["id"] for i in main.with_copies(items)] == [
        1, 4, 2, 3
    ]


def test_new_listing_in_migrated_database_is_seen_now(tmp_path, monkeypatch):

    # A database from before last_seen_at: the column is added without a
    # default, so a new listing must still be stored as seen today.
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.execute("""
        CREATE TABLE listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL, source_listing_id TEXT NOT NULL,
            title TEXT NOT NULL, price INTEGER NOT NULL,
            district TEXT NOT NULL, neighborhood TEXT,
            room_type TEXT NOT NULL, furnished INTEGER,
            building_age INTEGER, metro_walking_minutes INTEGER,
            listing_url TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source, source_listing_id))
    """)
    connection.commit()
    connection.close()

    monkeypatch.setattr(db_manager, "DB_PATH", path)
    db_manager.initialize_database()

    assert save() == "inserted"
    assert stored()["last_seen_at"] is not None
    assert len(db_manager.get_all_listings(seen_within_days=14)) == 1
