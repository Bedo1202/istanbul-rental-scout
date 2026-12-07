"""Metro walking time estimated from listing coordinates."""

import json
import sqlite3

import pytest

import main
import scrape
from analysis import transit
from analysis.transit import (
    distance_meters,
    nearest_station,
    station_label,
    valid_coordinates,
    walking_minutes,
)
from database import db_manager
from notifications.report_generator import format_metro
from processing.normalizer import normalize_listing, parse_coordinate
from scrapers.emlakjet import parse_detail_page

from test_scrapers import (
    BASE,
    fetcher_for,
    scrape_env,          # noqa: F401  (fixture)
    site_with_listings,
)


STATIONS = (
    {"name": "Kartal", "line": "M4", "lat": 40.90658, "lng": 29.21134},
    {"name": "Söğütlüçeşme", "line": "Marmaray",
     "lat": 40.991, "lng": 29.03765},
)

# Example listing in Kadıköy Hasanpaşa (coordinates from a real page).
HASANPASA = (40.99465986963558, 29.037213588154263)


def coordinates_script(lat, lng):
    """The listing coordinates as the real page embeds them."""

    return (
        '<script>self.__next_f.push([1,"{\\"location\\":{'
        f'\\"coordinates\\":{{\\"lat\\":{lat},\\"lng\\":{lng}}}'
        '}}"])</script>'
    )


# ---------------------------------------------------------------------------
# Distance and walking time
# ---------------------------------------------------------------------------

def test_distance_of_one_degree_latitude():

    assert distance_meters(41.0, 29.0, 42.0, 29.0) == pytest.approx(
        111_195, rel=0.001
    )


@pytest.mark.parametrize("meters, minutes", [
    (0, 1),
    (400, 7),        # 400 m * 1.3 / 80 m per min = 6.5 -> 7
    (615, 10),       # 9.99 -> 10
    (924, 16),
])
def test_walking_minutes(meters, minutes):

    assert walking_minutes(meters) == minutes


@pytest.mark.parametrize("lat, lng, valid", [
    (40.99, 29.03, True),
    (39.92, 32.85, False),       # Ankara
    (None, 29.03, False),
    (True, 29.03, False),
    (float("nan"), 29.03, False),
    ("40.99", 29.03, False),     # strings are parsed by the normalizer
])
def test_valid_coordinates(lat, lng, valid):

    assert valid_coordinates(lat, lng) is valid


def test_nearest_station():

    station = nearest_station(*HASANPASA, stations=STATIONS)

    assert station["name"] == "Söğütlüçeşme"
    assert 380 <= station["meters"] <= 450
    assert station["minutes"] == 7
    assert station_label(station) == "Söğütlüçeşme (Marmaray)"


def test_no_station_without_coordinates_or_data():

    assert nearest_station(None, None, stations=STATIONS) is None
    assert nearest_station(*HASANPASA, stations=()) is None


def test_missing_stations_file_means_no_stations(tmp_path):

    assert transit.load_stations.__wrapped__(tmp_path / "missing.json") == ()


# ---------------------------------------------------------------------------
# The real stations file
# ---------------------------------------------------------------------------

def test_stations_file_is_valid():

    data = json.loads(transit.STATIONS_FILE.read_text(encoding="utf-8"))
    stations = data["stations"]
    lines = {line for s in stations for line in s["line"].split(", ")}

    assert len(stations) >= 60
    assert lines == {"M4", "M5", "M8", "Marmaray"}

    for station in stations:
        assert station["name"]
        assert valid_coordinates(station["lat"], station["lng"])

    names = {(s["name"], s["line"]) for s in stations}
    assert ("Kartal", "M4") in names
    assert ("Söğütlüçeşme", "Marmaray") in names


def test_real_stations_give_expected_nearest_station():

    station = nearest_station(*HASANPASA)

    assert station["name"] == "Söğütlüçeşme"
    assert station["minutes"] <= 8


# ---------------------------------------------------------------------------
# Listing page -> normalizer
# ---------------------------------------------------------------------------

def test_detail_page_coordinates():

    page = "<dl></dl>" + coordinates_script(*HASANPASA)

    details = parse_detail_page(page)

    assert details["enlem"] == HASANPASA[0]
    assert details["boylam"] == HASANPASA[1]


def test_detail_page_without_coordinates():

    details = parse_detail_page("<dl><dt>Eşya Durumu</dt><dd>Eşyalı</dd></dl>")

    assert details["enlem"] is None
    assert details["boylam"] is None


def raw(**extra):
    return dict({
        "ilan_no": "1", "baslik": "Daire", "fiyat": 30000,
        "ilce": "Kadıköy", "oda_sayisi": "2+1", "url": "https://x/1",
    }, **extra)


@pytest.fixture
def fake_stations(monkeypatch):
    monkeypatch.setattr(transit, "load_stations", lambda: STATIONS)


def test_normalizer_estimates_metro_from_coordinates(fake_stations):

    listing = normalize_listing(
        raw(enlem=HASANPASA[0], boylam=HASANPASA[1]), "emlakjet"
    )

    assert listing.metro_walking_minutes == 7
    assert listing.nearest_station == "Söğütlüçeşme (Marmaray)"


def test_given_metro_time_is_kept(fake_stations):

    listing = normalize_listing(
        raw(metro_walking_minutes=3, enlem=HASANPASA[0], boylam=HASANPASA[1]),
        "emlakjet"
    )

    assert listing.metro_walking_minutes == 3
    assert listing.nearest_station is None


def test_no_coordinates_leaves_metro_unknown(fake_stations):

    listing = normalize_listing(raw(), "emlakjet")

    assert listing.metro_walking_minutes is None
    assert listing.nearest_station is None


@pytest.mark.parametrize("value, expected", [
    (40.5, 40.5), (41, 41.0), ("40,99", 40.99), (" 40.99 ", 40.99),
    ("abc", None), (None, None), (True, None), ([40.9], None),
])
def test_parse_coordinate(value, expected):

    assert parse_coordinate(value) == expected


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def test_report_metro_text():

    assert format_metro({"metro_walking_minutes": None}) == "Unknown"
    assert format_metro({"metro_walking_minutes": 12}) == "12 min"
    assert format_metro({
        "metro_walking_minutes": 7, "nearest_station": "Kartal (M4)"
    }) == "7 min to Kartal (M4), estimate"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def test_old_database_gets_station_column(tmp_path, monkeypatch):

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
        "district, room_type, listing_url) "
        "VALUES ('emlakjet', '1', 'Daire', 30000, 'Kadıköy', '2+1', 'u')"
    )
    connection.commit()
    connection.close()

    monkeypatch.setattr(db_manager, "DB_PATH", path)

    db_manager.initialize_database()
    db_manager.initialize_database()     # running twice is fine

    [row] = db_manager.get_all_listings()
    assert row["nearest_station"] is None
    assert row["title"] == "Daire"


def test_existing_listing_gets_missing_metro_only(fake_stations):

    db_manager.initialize_database()

    db_manager.save_listing(normalize_listing(raw(), "emlakjet"))
    status = db_manager.save_listing(normalize_listing(
        raw(enlem=HASANPASA[0], boylam=HASANPASA[1]), "emlakjet"
    ))

    [row] = db_manager.get_all_listings()
    assert status == "unchanged"
    assert row["metro_walking_minutes"] == 7
    assert row["nearest_station"] == "Söğütlüçeşme (Marmaray)"

    # A known walking time is not overwritten.
    db_manager.save_listing(normalize_listing(
        raw(metro_walking_minutes=2), "emlakjet"
    ))
    [row] = db_manager.get_all_listings()
    assert row["metro_walking_minutes"] == 7


def test_source_ids_with_metro_only(fake_stations):

    db_manager.initialize_database()
    db_manager.save_listing(normalize_listing(raw(ilan_no="1"), "emlakjet"))
    db_manager.save_listing(normalize_listing(
        raw(ilan_no="2", metro_walking_minutes=5), "emlakjet"
    ))

    assert db_manager.get_source_listing_ids("emlakjet") == {"1", "2"}
    assert db_manager.get_source_listing_ids(
        "emlakjet", with_metro_only=True
    ) == {"2"}


# ---------------------------------------------------------------------------
# scrape.py -> main.py
# ---------------------------------------------------------------------------

def site_with_coordinates():
    site = site_with_listings()
    page = f"{BASE}/ilan/kiralik-daire-2001"
    status, html = site.pages[page]
    # 2001 is about 150 m from Kartal M4.
    site.pages[page] = (status, html + coordinates_script(40.9078, 29.2121))
    return site


def stored_metro():
    return {
        row["source_listing_id"]: (
            row["metro_walking_minutes"], row["nearest_station"]
        )
        for row in db_manager.get_all_listings()
    }


def test_scraped_coordinates_reach_the_database(scrape_env):

    assert scrape.run(["emlakjet"], fetcher=fetcher_for(
        site_with_coordinates()
    )) == 0
    assert main.main() == 0

    metro = stored_metro()
    assert metro["2001"][1] == "Kartal (M4)"
    assert metro["2001"][0] <= 3
    assert metro["2003"] == (None, None)


def test_recheck_missing_metro_fills_stored_listings(scrape_env):

    # First run: pages without coordinates.
    assert scrape.run(["emlakjet"], fetcher=fetcher_for(
        site_with_listings()
    )) == 0
    assert main.main() == 0
    assert stored_metro()["2001"] == (None, None)

    # A normal run does not open stored listings again.
    site = site_with_coordinates()
    assert scrape.run(["emlakjet"], fetcher=fetcher_for(site)) == 0
    assert not any("/ilan/" in url for url in site.requests)
    assert main.main() == 0
    assert stored_metro()["2001"] == (None, None)

    # The one-off recheck opens them and fills the walking time in.
    site = site_with_coordinates()
    assert scrape.run(
        ["emlakjet", "--recheck-missing-metro"], fetcher=fetcher_for(site)
    ) == 0
    assert f"{BASE}/ilan/kiralik-daire-2001" in site.requests
    assert main.main() == 0
    assert stored_metro()["2001"][1] == "Kartal (M4)"
