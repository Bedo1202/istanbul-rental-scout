import smtplib

import pytest

import main
from database import db_manager
from models.listing import Listing
from notifications.price_drops import previous_price
from notifications.report_generator import (
    generate_html_report,
    generate_report
)
from scrapers import emlakjet
from scrapers.emlakjet import is_candidate


PROFILE = {
    "rooms": "2+1",
    "furnished": True,
    "furnished_required": False,
    "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000},
    "locations": ["Pendik"],
    "transport": {"maximum_walking_minutes": 15},
    "scoring": {"price": 35, "location": 30, "transport": 20,
                "building": 10, "listing_quality": 5, "furnished": 15}
}


@pytest.fixture
def env(tmp_path, monkeypatch):

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "drops_test.db")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(main, "load_search_profile", lambda: PROFILE)

    def forbidden(*args, **kwargs):
        raise AssertionError("Email must never be sent.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    db_manager.initialize_database()

    return tmp_path / "reports"


def save(listing_id, price, title=None):
    return db_manager.save_listing(Listing(
        source="emlakjet",
        source_listing_id=listing_id,
        title=title or f"Pendik 2+1 Daire {listing_id}",
        price=price,
        district="Pendik",
        neighborhood="Kurtköy",
        room_type="2+1",
        furnished=True,
        building_age=5,
        metro_walking_minutes=5,
        listing_url=f"https://www.emlakjet.com/ilan/daire-{listing_id}"
    ))


def db_id(listing_id):
    [row] = [
        row for row in db_manager.get_all_listings()
        if row["source_listing_id"] == listing_id
    ]
    return row["id"]


def run_and_read(env):
    """Run main --write-report, return the newest report text or None."""

    before = set(env.glob("rapor-*.txt")) if env.exists() else set()

    assert main.main(["--write-report"]) == 0

    new = set(env.glob("rapor-*.txt")) - before

    if not new:
        return None

    [path] = new
    return path.read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------------------
# previous_price
# ---------------------------------------------------------------------------

def test_previous_price_after_drop(env):

    save("1", 42000)
    save("1", 38000)

    assert previous_price(db_id("1")) == 42000


@pytest.mark.parametrize("prices", [[38000], [38000, 40000], [38000, 38000]])
def test_no_previous_price_without_drop(env, prices):

    for price in prices:
        save("1", price)

    assert previous_price(db_id("1")) is None


def test_only_the_latest_change_counts(env):

    save("1", 42000)
    save("1", 38000)
    save("1", 39000)

    assert previous_price(db_id("1")) is None


# ---------------------------------------------------------------------------
# main(): drops of already reported listings
# ---------------------------------------------------------------------------

def test_drop_of_reported_listing_is_reported_once(env):

    save("1", 38000)
    first = run_and_read(env)
    assert "Pendik 2+1 Daire 1" in first

    save("1", 36000)
    second = run_and_read(env)

    assert second.splitlines()[0] == (
        "0 new matching listings, 0 new listings to check, 1 price drops"
    )
    assert "PRICE DROPS" in second
    assert "Price: 36000 TL (was 38000 TL, -2000 TL)" in second

    # Same price again: nothing new.
    assert run_and_read(env) is None


def test_further_drop_is_reported_again(env):

    save("1", 38000)
    run_and_read(env)
    save("1", 36000)
    run_and_read(env)

    save("1", 34000)
    third = run_and_read(env)

    assert "Price: 34000 TL (was 36000 TL, -2000 TL)" in third


def test_price_increase_is_not_reported(env):

    save("1", 38000)
    run_and_read(env)

    save("1", 39000)

    assert run_and_read(env) is None


def test_listing_dropping_into_budget_is_reported_as_new(env):

    # Watched above budget: saved, but not reported.
    save("1", 44000)
    assert run_and_read(env) is None

    save("1", 39000)
    report = run_and_read(env)

    assert report.splitlines()[0] == (
        "1 new matching listings, 0 new listings to check"
    )
    assert "PRICE DROPS" not in report
    assert "Price: 39000 TL (was 44000 TL, -5000 TL)" in report


def test_dry_run_does_not_record_drops(env, capsys):

    save("1", 38000)
    run_and_read(env)
    save("1", 36000)

    assert main.main() == 0
    assert "New price drops: 1" in capsys.readouterr().out

    # Still unreported for the scheduled run.
    assert "PRICE DROPS" in run_and_read(env)


def test_html_report_is_written_next_to_text_report(env):

    save("1", 38000)
    run_and_read(env)

    [text_path] = env.glob("rapor-*.txt")
    html_path = text_path.with_suffix(".html")

    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")
    assert 'href="https://www.emlakjet.com/ilan/daire-1"' in content
    assert not list(env.glob("*.part"))


# ---------------------------------------------------------------------------
# Report formats
# ---------------------------------------------------------------------------

def item(**changes):
    listing = {
        "id": 1,
        "source": "emlakjet",
        "source_listing_id": "20172041",
        "title": "Pendik 2+1",
        "price": 36000,
        "district": "Pendik",
        "room_type": "2+1",
        "furnished": 1,
        "listing_url": "https://www.emlakjet.com/ilan/pendik-20172041"
    }
    listing.update(changes)
    return {"listing": listing, "scoring": {"score": 70, "coverage": 80}}


def test_text_report_shows_link_and_listing_number_under_title():

    lines = generate_report([item()]).splitlines()
    title = lines.index("#1 - Pendik 2+1")

    assert lines[title + 1] == (
        "URL: https://www.emlakjet.com/ilan/pendik-20172041"
    )
    assert lines[title + 2] == "Listing: emlakjet #20172041"


def test_html_report_links_titles_and_copies():

    entry = item()
    entry["duplicates"] = [{"listing_url": "https://www.emlakjet.com/ilan/x-2"}]

    page = generate_html_report([entry])

    assert (
        '<a href="https://www.emlakjet.com/ilan/pendik-20172041" '
        'target="_blank" rel="noopener noreferrer">Pendik 2+1</a>'
    ) in page
    assert 'href="https://www.emlakjet.com/ilan/x-2"' in page
    assert "emlakjet #20172041" in page


def test_html_report_escapes_source_text():

    page = generate_html_report([item(
        title='<script>alert(1)</script>',
        neighborhood='"><img src=x>'
    )])

    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "<img" not in page


@pytest.mark.parametrize("url", [
    "javascript:alert(1)",
    "data:text/html,x",
    None
])
def test_html_report_never_links_unsafe_urls(url):

    page = generate_html_report([item(listing_url=url)])

    assert "href=" not in page


def test_html_report_marks_price_drop():

    entry = item()
    entry["previous_price"] = 38000

    page = generate_html_report([], [], [entry])

    assert "PRICE DROPS" in page
    assert '<td class="drop">36000 TL (was 38000 TL, -2000 TL)</td>' in page


def test_empty_html_report():

    assert "No matching listings found." in generate_html_report([])


# ---------------------------------------------------------------------------
# Scraper watch margin
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("price, plain, watched", [
    (40000, True, True),
    (46000, False, True),
    (46001, False, False),
    (19999, False, False),
])
def test_watch_margin(price, plain, watched):

    listing = {"fiyat": price, "oda_sayisi": "2+1", "ilce": "Pendik"}

    assert is_candidate(listing, PROFILE) is plain
    assert is_candidate(
        listing, PROFILE, margin=emlakjet.WATCH_MARGIN
    ) is watched


def test_drop_into_budget_is_not_reported_twice(env):
    """
    A watched listing that drops into the budget is reported once, as a
    new listing with the drop noted, and not again as a PRICE DROP.
    """

    save("1", 44000)
    run_and_read(env)

    save("1", 39000)
    assert "(was 44000 TL" in run_and_read(env)

    assert run_and_read(env) is None
