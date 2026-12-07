import smtplib

import pytest

import main
from analysis.duplicates import collapse_duplicates
from database import db_manager
from models.listing import Listing
from notifications.report_generator import generate_report


def item(listing_id, score=60, **changes):
    listing = {
        "id": listing_id,
        "source": "emlakjet",
        "title": "Kurtköy Mesken Bloklarında Ara Kat 2+1",
        "price": 33250,
        "district": "Pendik",
        "neighborhood": "Kurtköy",
        "room_type": "2+1",
        "listing_url": f"https://example.com/{listing_id}"
    }
    listing.update(changes)
    return {"listing": listing, "scoring": {"score": score, "coverage": 80}}


def ids(items):
    return [entry["listing"]["id"] for entry in items]


def test_identical_reposts_are_shown_once():

    result = collapse_duplicates([item(1), item(2)])

    assert ids(result) == [1]
    assert [d["id"] for d in result[0]["duplicates"]] == [2]


def test_oldest_listing_is_kept_even_if_ranked_lower():

    # Already-notified flats keep their identity when a re-post appears.
    result = collapse_duplicates([item(7, score=70), item(3, score=65)])

    assert ids(result) == [3]
    assert [d["id"] for d in result[0]["duplicates"]] == [7]


def test_spelling_and_spacing_differences_still_match():

    result = collapse_duplicates([
        item(1),
        item(2, title="KURTKÖY  Mesken Bloklarında Ara Kat 2+1",
             district="PENDİK", neighborhood="Kurtkoy", room_type="2 + 1")
    ])

    assert ids(result) == [1]


@pytest.mark.parametrize("changes", [
    {"price": 33000},
    {"title": "Kurtköy Mesken Bloklarında Bahçe Katı 2+1"},
    {"neighborhood": "Yenişehir"},
    {"district": "Kartal"},
    {"room_type": "3+1"},
    {"source": "hepsiemlak"},
])
def test_any_difference_keeps_listings_separate(changes):

    result = collapse_duplicates([item(1), item(2, **changes)])

    assert ids(result) == [1, 2]
    assert result[0]["duplicates"] == []


def test_order_is_preserved_and_unrelated_items_untouched():

    result = collapse_duplicates([
        item(5, score=80, price=25000),
        item(1, score=60),
        item(9, score=50, price=30000),
        item(2, score=60)
    ])

    assert ids(result) == [5, 1, 9]
    assert [len(entry["duplicates"]) for entry in result] == [0, 1, 0]


def test_input_items_are_not_modified():

    original = [item(1), item(2)]

    collapse_duplicates(original)

    assert "duplicates" not in original[0]


def test_report_lists_other_copies():

    [entry] = collapse_duplicates([item(1), item(2), item(3)])

    report = generate_report([entry])

    assert "URL: https://example.com/1" in report
    assert "Also listed as: https://example.com/2" in report
    assert "Also listed as: https://example.com/3" in report
    assert "Matching listings: 1" in report


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------

@pytest.fixture
def db_env(tmp_path, monkeypatch):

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

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "dupes_test.db")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "load_search_profile", lambda: profile)

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen in dry run.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    db_manager.initialize_database()


def save(listing_id, price=33250, metro=None):
    db_manager.save_listing(Listing(
        source="emlakjet",
        source_listing_id=listing_id,
        title="Kurtköy Mesken Bloklarında Ara Kat 2+1",
        price=price,
        district="Pendik",
        neighborhood="Kurtköy",
        room_type="2+1",
        furnished=False,
        building_age=11,
        metro_walking_minutes=metro,
        listing_url=f"https://example.com/{listing_id}"
    ))


def test_main_reports_reposted_flat_once(db_env, capsys):

    save("20175275")
    save("20175549")
    save("20175300", price=30000)

    assert main.main() == 0

    output = capsys.readouterr().out
    report = output[output.index("GENERATED REPORT"):]

    assert "To check (metro distance unknown): 2" in output
    assert "Listings to check: 2" in report
    assert report.count("URL: https://example.com/20175275") == 1
    assert "Also listed as: https://example.com/20175549" in report
    assert "URL: https://example.com/20175549" not in report
    assert "URL: https://example.com/20175300" in report

    # Both rows stay in the database.
    assert len(db_manager.get_all_listings()) == 3
