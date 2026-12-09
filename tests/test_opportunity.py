"""Trips to the user's places, comparable prices and the opportunity score."""

import json
import sys
from pathlib import Path

import pytest

from analysis import commute as commute_module
from analysis.commute import LINES, TRANSFERS, commute, leg, network
from analysis.market import MIN_COMPARABLES, compare, market_index
from analysis.opportunity import market_points, opportunity, trip_points
from analysis.transit import distance_meters, load_stations
from database import db_manager
from models.listing import Listing
from processing.normalizer import normalize_listing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import backfill_coordinates        # noqa: E402


KULLIYE = {"key": "kulliye", "lat": 40.9600, "lng": 29.1340,
           "good_minutes": 25, "max_minutes": 70, "weight": 40}
KADIKOY = {"key": "kadikoy", "lat": 40.9905, "lng": 29.0245,
           "good_minutes": 30, "max_minutes": 75, "weight": 20}


def station(line, name):
    nodes, _ = network()
    return nodes[(line, name)]


# ---------------------------------------------------------------------------
# Network data
# ---------------------------------------------------------------------------

def test_every_line_station_is_in_the_stations_file():

    nodes, _ = network()

    for line, names in LINES.items():
        for name in names:
            assert (line, name) in nodes, f"{name} ({line}) missing"


def test_consecutive_stations_are_close():

    # A wrong order would link stations far apart.
    for line, names in LINES.items():
        for a, b in zip(names, names[1:]):
            meters = distance_meters(*station(line, a), *station(line, b))
            assert meters < 3500, f"{line}: {a} -> {b} is {meters:.0f} m"


def test_transfers_join_real_interchanges_only():

    for (name, line_a, line_b) in TRANSFERS:
        meters = distance_meters(
            *station(line_a, name), *station(line_b, name)
        )
        assert meters < 700, f"{name} {line_a}-{line_b}: {meters:.0f} m"

    # Same name, far apart: not an interchange.
    assert ("Maltepe", "M4", "Marmaray") not in TRANSFERS
    assert ("Kartal", "M4", "Marmaray") not in TRANSFERS


# ---------------------------------------------------------------------------
# Trips
# ---------------------------------------------------------------------------

def test_no_coordinates_means_no_trip():

    assert commute(None, None, KADIKOY) is None
    assert commute(10.0, 10.0, KADIKOY) is None      # outside Istanbul


def test_short_distance_is_walked_directly():

    trip = commute(40.9890, 29.0270, KADIKOY)        # Kadıköy, 400 m

    assert trip["route"] == "doğrudan yürüme"
    assert trip["minutes"] <= 10


def test_walk_or_bus_whichever_is_faster():

    assert leg(300)[1] == "yürüme"
    assert leg(3000)[1] == "otobüs"


def test_m4_ride_to_kadikoy():

    # Next to M4 Kartal: the M4 runs straight to Kadıköy.
    lat, lng = station("M4", "Kartal")
    trip = commute(lat + 0.0005, lng, KADIKOY)

    assert "Kartal (M4) → Kadıköy (M4)" in trip["route"]
    assert 35 <= trip["minutes"] <= 50


def test_transfer_needed_from_m5_to_kadikoy():

    lat, lng = station("M5", "Ümraniye")
    trip = commute(lat, lng, KADIKOY)

    assert trip is not None
    assert 30 <= trip["minutes"] <= 60


def test_trips_get_longer_with_distance():

    near = commute(*station("M4", "Küçükyalı"), KULLIYE)["minutes"]
    middle = commute(*station("M4", "Kartal"), KULLIYE)["minutes"]
    far = commute(*station("M4", "Kurtköy"), KULLIYE)["minutes"]

    assert near < middle < far


def test_without_station_data_only_direct_trips(monkeypatch):

    monkeypatch.setattr(commute_module, "load_stations", lambda: ())
    commute_module.network.cache_clear()
    commute_module.times_to.cache_clear()

    try:
        assert commute(40.9890, 29.0270, KADIKOY)["route"] == "doğrudan yürüme"
        assert commute(40.88, 29.23, KADIKOY) is None
    finally:
        commute_module.network.cache_clear()
        commute_module.times_to.cache_clear()


# ---------------------------------------------------------------------------
# Comparable prices
# ---------------------------------------------------------------------------

def flat(listing_id, price, neighborhood="Fındıklı", rooms="2+1",
         furnished=0, district="Maltepe", title=None):
    return {
        "id": listing_id, "source": "emlakjet", "price": price,
        "title": title or f"Daire {listing_id}", "district": district,
        "neighborhood": neighborhood, "room_type": rooms,
        "furnished": furnished,
    }


def test_compares_with_same_neighborhood_rooms_and_furnished():

    listings = [flat(i, 30000) for i in range(1, 5)] + [flat(9, 24000)]
    result = compare(listings[-1], market_index(listings))

    assert result["median"] == 30000
    assert result["count"] == 4
    assert result["diff_pct"] == -20.0
    assert result["group"] == "Fındıklı 2+1 eşyasız"


def test_falls_back_to_district_with_few_neighbors():

    listings = (
        [flat(i, 30000, neighborhood=f"M{i}") for i in range(1, 6)]
        + [flat(9, 33000, neighborhood="Tek")]
    )
    result = compare(listings[-1], market_index(listings))

    assert result["group"] == "Maltepe 2+1 eşyasız"
    assert result["diff_pct"] == 10.0


def test_listing_and_its_copies_are_not_their_own_comparables():

    copies = [flat(i, 20000, title="Aynı daire") for i in range(1, 6)]
    others = [flat(10 + i, 30000) for i in range(MIN_COMPARABLES)]
    result = compare(copies[0], market_index(copies + others))

    assert result["count"] == MIN_COMPARABLES
    assert result["median"] == 30000


def test_too_few_comparables_gives_none():

    listings = [flat(i, 30000) for i in range(1, MIN_COMPARABLES)]

    assert compare(listings[0], market_index(listings)) is None


def test_rooms_are_not_mixed():

    listings = [flat(i, 45000, rooms="3+1") for i in range(1, 8)]

    assert compare(flat(9, 30000), market_index(listings)) is None


# ---------------------------------------------------------------------------
# Opportunity score
# ---------------------------------------------------------------------------

def test_trip_points():

    assert trip_points(20, KULLIYE) == 100
    assert trip_points(70, KULLIYE) == 0
    assert trip_points(47.5, KULLIYE) == pytest.approx(50)


def test_market_points():

    assert market_points(0, 20) == 50
    assert market_points(-20, 20) == 100
    assert market_points(-40, 20) == 100
    assert market_points(25, 20) == 0


PROFILE = {
    "destinations": [KULLIYE, KADIKOY],
    "opportunity": {"market_weight": 25, "score_weight": 15,
                    "market_range_pct": 20},
}


def test_closer_and_cheaper_listing_scores_higher():

    near = dict(flat(1, 25000), latitude=40.9590, longitude=29.1300)
    far = dict(flat(2, 35000), latitude=40.8800, longitude=29.2300)
    others = [flat(10 + i, 30000) for i in range(MIN_COMPARABLES)]
    index = market_index([near, far] + others)

    good = opportunity(near, 60, PROFILE, index)
    bad = opportunity(far, 60, PROFILE, index)

    assert good["score"] > bad["score"]
    assert good["coverage"] == bad["coverage"] == 100


def test_unknown_parts_are_left_out():

    result = opportunity(flat(1, 25000), 80, PROFILE, market_index([]))

    assert result["trips"] == {"kulliye": None, "kadikoy": None}
    assert result["market"] is None
    assert result["score"] == 80                # only the normal score
    assert result["coverage"] == 15


# ---------------------------------------------------------------------------
# Coordinates in the database
# ---------------------------------------------------------------------------

def raw(**extra):
    return dict({
        "ilan_no": "1", "baslik": "Daire", "fiyat": 30000,
        "ilce": "Maltepe", "mahalle": "Fındıklı", "oda_sayisi": "2+1",
        "url": "https://x/1",
    }, **extra)


def test_coordinates_are_stored_and_filled_in_once():

    db_manager.initialize_database()

    db_manager.save_listing(normalize_listing(raw(), "emlakjet"))
    db_manager.save_listing(normalize_listing(
        raw(enlem=40.95, boylam=29.13), "emlakjet"
    ))
    db_manager.save_listing(normalize_listing(
        raw(enlem=40.10, boylam=29.10), "emlakjet"      # outside: ignored
    ))
    db_manager.save_listing(normalize_listing(
        raw(enlem=40.96, boylam=29.14), "emlakjet"      # not overwritten
    ))

    [row] = db_manager.get_all_listings()
    assert (row["latitude"], row["longitude"]) == (40.95, 29.13)


def test_backfill_from_import_files(tmp_path):

    db_manager.initialize_database()
    db_manager.save_listing(normalize_listing(raw(), "emlakjet"))

    (tmp_path / "a.json").write_text(json.dumps([
        raw(enlem="40,95", boylam="29,13"),
        raw(ilan_no="2", enlem=1, boylam=1),
    ]), encoding="utf-8")

    found = backfill_coordinates.coordinates_from_files(tmp_path)

    assert found == {"1": (40.95, 29.13)}
    assert backfill_coordinates.backfill(found) == 1
    assert backfill_coordinates.backfill(found) == 0


# ---------------------------------------------------------------------------
# Review follow-ups (exact costs, transfers, weighting)
# ---------------------------------------------------------------------------

def test_transfer_waits_for_the_line_entered():

    from analysis.commute import RIDE_MINUTES, WAIT_MINUTES, times_to

    # Destination at Kadıköy M4; start on Marmaray at Söğütlüçeşme:
    # ride 1 stop to Ayrılık Çeşmesi, change to M4 (walk 4 + wait for
    # M4), ride 1 stop to Kadıköy, walk the last leg.
    kadikoy = station("M4", "Kadıköy")
    to_dest = times_to(*kadikoy)

    last_leg = to_dest[("M4", "Kadıköy")][0]
    expected = (
        RIDE_MINUTES["Marmaray"] + 4 + WAIT_MINUTES["M4"]
        + RIDE_MINUTES["M4"] + last_leg
    )

    assert to_dest[("Marmaray", "Söğütlüçeşme")][0] == pytest.approx(expected)


def test_first_wait_is_counted_once():

    from analysis.commute import RIDE_MINUTES, WAIT_MINUTES, walk_minutes

    lat, lng = station("M4", "Kozyatağı")
    trip = commute(lat, lng, {"lat": station("M4", "Kadıköy")[0],
                              "lng": station("M4", "Kadıköy")[1]})

    stops = LINES["M4"].index("Kozyatağı")
    expected = (
        walk_minutes(0) + WAIT_MINUTES["M4"] + stops * RIDE_MINUTES["M4"]
        + walk_minutes(0)
    )

    assert trip["minutes"] == pytest.approx(expected, abs=1)


def test_walking_transfers_are_only_the_known_close_pairs():

    from analysis.commute import WALKING_TRANSFER_METERS

    nodes, _ = network()
    explicit = {frozenset(((a, n), (b, n))) for n, a, b in TRANSFERS}
    walking = set()

    for (line_a, name), coords_a in nodes.items():
        for (line_b, other), coords_b in nodes.items():
            pair = frozenset(((line_a, name), (line_b, other)))
            if (
                name == other and line_a < line_b and pair not in explicit
                and distance_meters(*coords_a, *coords_b)
                <= WALKING_TRANSFER_METERS
            ):
                walking.add((name, line_a, line_b))

    assert walking == {
        ("Bostancı", "M4", "Marmaray"),
        ("Küçükyalı", "M4", "Marmaray"),
        ("Pendik", "M4", "Marmaray"),
    }


def test_zero_price_is_not_compared():

    listings = [flat(i, 30000) for i in range(1, 6)] + [flat(9, 0)]

    assert compare(listings[-1], market_index(listings)) is None
    assert compare(listings[0], market_index(listings))["median"] == 30000


def test_furnished_falls_back_to_mixed_group_with_label():

    listings = (
        [flat(i, 30000, furnished=0) for i in range(1, 4)]
        + [flat(10 + i, 34000, furnished=1) for i in range(2)]
        + [flat(9, 27000, furnished=0)]
    )
    result = compare(listings[-1], market_index(listings))

    assert result["group"] == "Fındıklı 2+1"            # no "eşyasız"
    assert result["count"] == 5


def test_weighted_average_with_some_parts_missing():

    # Near the Külliye, no comparables: trips 40+20, score 15 known.
    lat, lng = 40.9590, 29.1300
    listing = dict(flat(1, 25000), latitude=lat, longitude=lng)
    result = opportunity(listing, 40, PROFILE, market_index([]))

    kulliye = result["parts"]["kulliye"]
    kadikoy = result["parts"]["kadikoy"]
    expected = (kulliye * 40 + kadikoy * 20 + 40 * 15) / 75

    assert result["market"] is None
    assert result["coverage"] == 75
    assert result["score"] == pytest.approx(expected, abs=0.6)


def test_bad_configuration_does_not_crash():

    assert trip_points(30, {"good_minutes": 40, "max_minutes": 30}) == 100
    assert trip_points(50, {"good_minutes": 40, "max_minutes": 30}) == 0
    assert market_points(-10, 0) == market_points(-10, 20)

    profile = {"destinations": [dict(KADIKOY, weight=-5)],
               "opportunity": {"market_weight": 0, "score_weight": 0}}
    result = opportunity(flat(1, 25000), 70, profile, market_index([]))

    assert result["score"] is None
    assert result["coverage"] == 0
