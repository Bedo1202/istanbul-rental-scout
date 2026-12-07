
import pytest

from analysis.filter_engine import evaluate_listing
from analysis.scoring_engine import (
    calculate_location_score,
    calculate_price_score,
    calculate_transport_score,
    calculate_building_score,
    score_listing
)


# Test profile
@pytest.fixture
def profile():

    return {
        "budget": {
            "min": 20000,
            "max": 30000
        },
        "locations": [
            "Kadikoy",
            "Maltepe",
            "Kartal",
            "Uskudar",
            "Pendik"
        ],
        "rooms": "2+1",
        "furnished": True,
        "transport": {
            "maximum_walking_minutes": 15
        },
        "scoring": {
            "price": 35,
            "location": 30,
            "transport": 20,
            "building": 10,
            "listing_quality": 5
        }
    }


# 1. Price score tests

def test_minimum_budget_gets_100_points(profile):

    result = calculate_price_score(20000, profile)

    assert result == 100


def test_middle_budget_gets_50_points(profile):

    result = calculate_price_score(25000, profile)

    assert result == 50


def test_maximum_budget_gets_zero_points(profile):

    result = calculate_price_score(30000, profile)

    assert result == 0


# 2. Transport score tests

def test_maximum_metro_distance_gets_zero_points(profile):

    result = calculate_transport_score(15, profile)

    assert result == 0


def test_zero_metro_distance_gets_100_points(profile):

    result = calculate_transport_score(0, profile)

    assert result == 100


# 3. Building score tests

def test_new_building_gets_100_points():

    result = calculate_building_score(0)

    assert result == 100


def test_30_year_old_building_gets_zero_points():

    result = calculate_building_score(30)

    assert result == 0


def test_negative_building_age_raises_error():

    with pytest.raises(ValueError):

        calculate_building_score(-1)


# 4. Missing information test

def test_missing_building_age_does_not_get_zero_score(profile):

    listing = {
        "title": "Kadikoy 2+1 Furnished Apartment",
        "price": 25000,
        "district": "Kadikoy",
        "room_type": "2+1",
        "furnished": 1,
        "neighborhood": "Moda",
        "listing_url": "https://example.com/listing/1",
        "metro_walking_minutes": 5,
        "building_age": None
    }

    result = score_listing(listing, profile)

    assert result["breakdown"]["building"] is None

    assert result["coverage"] == 90


# 5. Turkish text in location scoring (Sprint 2 regression)
#
# Before the fix, scoring used str.casefold(), which keeps Turkish
# letters: "Üsküdar".casefold() == "üsküdar" != "uskudar". The filter
# engine accepted these listings as MATCH, but scoring gave 0 location
# points (30% of the total weight).

@pytest.mark.parametrize("district", [
    "Uskudar",
    "Üsküdar",
    "ÜSKÜDAR",
    "üsküdar",
    "  Üsküdar ",
    "Kadıköy",
    "KADIKÖY",
    "kadiköy"
])
def test_turkish_spellings_get_full_location_score(profile, district):

    assert calculate_location_score(district, profile) == 100


@pytest.mark.parametrize("district", ["Beşiktaş", "Besiktas", "Sisli"])
def test_unpreferred_district_still_gets_zero(profile, district):

    assert calculate_location_score(district, profile) == 0


def test_turkish_spelling_in_profile_matches_ascii_listing(profile):

    profile["locations"] = ["Üsküdar", "Kadıköy"]

    assert calculate_location_score("Uskudar", profile) == 100
    assert calculate_location_score("KADIKOY", profile) == 100


@pytest.mark.parametrize("district", [
    "Üsküdar", "ÜSKÜDAR", "Kadıköy", "KADIKÖY", "Beşiktaş", "Uskudar"
])
def test_filter_and_scoring_agree_on_district(profile, district):
    """A district accepted by the filter must get full location points."""

    listing = {
        "price": 25000,
        "district": district,
        "room_type": "2+1",
        "furnished": True,
        "metro_walking_minutes": 5
    }

    filter_accepts = "District not preferred" not in (
        evaluate_listing(listing, profile)["reasons"]
    )

    location_score = calculate_location_score(district, profile)

    assert location_score == (100 if filter_accepts else 0)


def test_turkish_and_ascii_spelling_get_same_total_score(profile):

    base = {
        "title": "2+1",
        "price": 25000,
        "room_type": "2+1",
        "furnished": 1,
        "neighborhood": "Merkez",
        "listing_url": "https://example.com/1",
        "metro_walking_minutes": 6,
        "building_age": 10
    }

    ascii_score = score_listing({**base, "district": "Uskudar"}, profile)
    turkish_score = score_listing({**base, "district": "ÜSKÜDAR"}, profile)

    assert turkish_score["score"] == ascii_score["score"]
    assert turkish_score["breakdown"]["location"] == 100


def test_scoring_weights_are_unchanged(profile):
    """The fix must not change the weighting algorithm."""

    listing = {
        "title": "t",
        "price": 25000,
        "district": "Kadikoy",
        "room_type": "2+1",
        "furnished": 1,
        "neighborhood": "Moda",
        "listing_url": "u",
        "metro_walking_minutes": 6,
        "building_age": 15
    }

    result = score_listing(listing, profile)

    # price 50, location 100, transport 60, building 50, quality 100
    expected = (
        50 * 35 + 100 * 30 + 60 * 20 + 50 * 10 + 100 * 5
    ) / 100

    assert result["score"] == round(expected, 2)
    assert result["coverage"] == 100


@pytest.mark.parametrize("minutes, expected", [
    (0, 100.0), (10, 100.0), (15, 66.67), (20, 33.33), (25, 0.0), (30, 0.0),
])
def test_transport_score_full_up_to_preferred_walk(minutes, expected):

    profile = {"transport": {
        "preferred_walking_minutes": 10, "maximum_walking_minutes": 25
    }}

    assert calculate_transport_score(minutes, profile) == pytest.approx(
        expected, abs=0.01
    )


def test_transport_score_without_preferred_walk_is_unchanged():

    profile = {"transport": {"maximum_walking_minutes": 15}}

    assert calculate_transport_score(5, profile) == pytest.approx(66.67, abs=0.01)


def test_preferred_walk_not_below_maximum_still_scores():

    profile = {"transport": {
        "preferred_walking_minutes": 30, "maximum_walking_minutes": 25
    }}

    assert calculate_transport_score(24, profile) == 100.0
    assert calculate_transport_score(25, profile) == 0.0
