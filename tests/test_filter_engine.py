
import pytest

from analysis.filter_engine import (
    evaluate_listing,
    filter_listings,
    normalize_text
)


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
        }
    }


@pytest.fixture
def valid_listing():

    return {
        "title": "Kadikoy 2+1 Furnished Apartment",
        "price": 25000,
        "district": "Kadikoy",
        "room_type": "2+1",
        "furnished": 1,
        "metro_walking_minutes": 5
    }


def test_valid_listing_returns_match(profile, valid_listing):

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "MATCH"
    assert result["reasons"] == []


def test_over_budget_listing_returns_rejected(
    profile, valid_listing
):

    valid_listing["price"] = 35000

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "REJECTED"
    assert "Price outside budget" in result["reasons"]


def test_missing_metro_information_returns_review(
    profile, valid_listing
):

    valid_listing["metro_walking_minutes"] = None

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "REVIEW"


def test_unpreferred_district_returns_rejected(
    profile, valid_listing
):

    valid_listing["district"] = "Besiktas"

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "REJECTED"
    assert "District not preferred" in result["reasons"]


def test_over_budget_and_missing_information_returns_rejected(
    profile, valid_listing
):

    valid_listing["price"] = 35000
    valid_listing["metro_walking_minutes"] = None

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "REJECTED"


def test_turkish_text_normalization():

    result = normalize_text("Üsküdar")

    assert result == "uskudar"


def test_filter_listings_separates_results(
    profile, valid_listing
):

    second_listing = valid_listing.copy()
    second_listing["price"] = 35000

    third_listing = valid_listing.copy()
    third_listing["metro_walking_minutes"] = None

    results = filter_listings(
        [valid_listing, second_listing, third_listing],
        profile
    )

    assert len(results["MATCH"]) == 1
    assert len(results["REJECTED"]) == 1
    assert len(results["REVIEW"]) == 1


# Room type spacing (Sprint 2 regression)
#
# Before the fix, "2 + 1" was compared as the text "2 + 1" against the
# profile's "2+1", so a matching apartment was REJECTED with
# "Room type does not match".

@pytest.mark.parametrize("room_type", [
    "2+1", "2 + 1", "2 +1", "2+ 1", " 2 + 1 ", "2 + 1"
])
def test_room_type_spacing_variants_match(profile, valid_listing, room_type):

    valid_listing["room_type"] = room_type

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "MATCH"


@pytest.mark.parametrize("room_type", ["3+1", "3 + 1", "1+1", "21", "2+0"])
def test_different_room_types_still_rejected(
    profile, valid_listing, room_type
):

    valid_listing["room_type"] = room_type

    result = evaluate_listing(valid_listing, profile)

    assert result["status"] == "REJECTED"
    assert "Room type does not match" in result["reasons"]


def test_profile_room_type_with_spaces_matches(profile, valid_listing):

    profile["rooms"] = "2 + 1"

    assert evaluate_listing(valid_listing, profile)["status"] == "MATCH"
