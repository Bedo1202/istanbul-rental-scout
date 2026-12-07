"""
Furnished as a preference (not a requirement), the lower budget for
unfurnished homes, and the report's "to check" section for listings
whose only gap is the metro distance.
"""

import smtplib

import pytest

import main
from analysis.filter_engine import evaluate_listing
from analysis.scoring_engine import calculate_furnished_score, score_listing
from database import db_manager
from models.listing import Listing
from notifications.report_generator import generate_report


@pytest.fixture
def profile():
    return {
        "rooms": "2+1",
        "furnished": True,
        "furnished_required": False,
        "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000},
        "locations": ["Pendik", "Maltepe"],
        "transport": {"maximum_walking_minutes": 15},
        "scoring": {"price": 35, "location": 30, "transport": 20,
                    "building": 10, "listing_quality": 5, "furnished": 15}
    }


def make_listing(**changes):
    listing = {
        "id": 1,
        "title": "Daire",
        "price": 33000,
        "district": "Pendik",
        "neighborhood": "Kurtkoy",
        "room_type": "2+1",
        "furnished": 1,
        "building_age": 10,
        "metro_walking_minutes": 5,
        "listing_url": "https://example.com/1"
    }
    listing.update(changes)
    return listing


# ---------------------------------------------------------------------------
# Filter
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("furnished, price, status", [
    (1, 40000, "MATCH"),      # furnished: up to the normal maximum
    (1, 40001, "REJECTED"),
    (0, 35000, "MATCH"),      # unfurnished: no longer rejected as such
    (0, 35001, "REJECTED"),   # ... but has a lower ceiling
    (0, 40000, "REJECTED"),
])
def test_unfurnished_budget(profile, furnished, price, status):

    result = evaluate_listing(
        make_listing(furnished=furnished, price=price), profile
    )

    assert result["status"] == status


def test_unfurnished_rejection_reason_is_specific(profile):

    result = evaluate_listing(make_listing(furnished=0, price=38000), profile)

    assert result["reasons"] == [
        "Price outside budget for an unfurnished listing"
    ]


def test_unknown_furnished_is_review_not_rejected_by_unfurnished_limit(
    profile
):

    result = evaluate_listing(make_listing(furnished=None, price=38000), profile)

    assert result["status"] == "REVIEW"
    assert result["reasons"] == ["Furnished information missing"]


def test_profile_without_unfurnished_limit_uses_normal_budget(profile):

    del profile["budget"]["unfurnished_max"]

    result = evaluate_listing(make_listing(furnished=0, price=40000), profile)

    assert result["status"] == "MATCH"


def test_furnished_still_required_by_default(profile):
    """Profiles without furnished_required keep the old behavior."""

    del profile["furnished_required"]

    result = evaluate_listing(make_listing(furnished=0), profile)

    assert result["status"] == "REJECTED"
    assert "Furnished preference does not match" in result["reasons"]


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def test_unfurnished_gets_half_the_furnished_points(profile):

    assert calculate_furnished_score(True, profile) == 100
    assert calculate_furnished_score(1, profile) == 100
    assert calculate_furnished_score(False, profile) == 50
    assert calculate_furnished_score(0, profile) == 50
    assert calculate_furnished_score(None, profile) is None


def test_preference_for_unfurnished_reverses_the_points(profile):

    profile["furnished"] = False

    assert calculate_furnished_score(False, profile) == 100
    assert calculate_furnished_score(True, profile) == 50


def test_furnished_weight_in_total_score(profile):

    furnished = score_listing(make_listing(furnished=1), profile)
    unfurnished = score_listing(make_listing(furnished=0), profile)

    # Same listing otherwise: the gap is 50 points * 15 / 115 weight.
    assert furnished["score"] - unfurnished["score"] == pytest.approx(
        50 * 15 / 115, abs=0.01
    )
    assert furnished["breakdown"]["furnished"] == 100
    assert unfurnished["breakdown"]["furnished"] == 50
    assert furnished["coverage"] == 100


def test_missing_metro_is_left_out_of_the_score(profile):

    result = score_listing(make_listing(metro_walking_minutes=None), profile)

    assert result["breakdown"]["transport"] is None
    # 20 of 115 weight missing.
    assert result["coverage"] == pytest.approx(95 / 115 * 100, abs=0.01)


def test_profile_without_furnished_weight_is_scored_as_before(profile):

    del profile["scoring"]["furnished"]

    result = score_listing(make_listing(), profile)

    assert "furnished" not in result["breakdown"]
    assert result["coverage"] == 100


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def scored(listing, score):
    return {"listing": listing, "scoring": {"score": score, "coverage": 80}}


def test_report_has_separate_to_check_section():

    report = generate_report(
        [scored(make_listing(title="Match A"), 70)],
        [scored(make_listing(title="Check B", metro_walking_minutes=None), 60)]
    )

    assert "Matching listings: 1" in report
    assert "Listings to check: 1" in report
    assert report.index("Match A") < report.index("TO CHECK") < report.index(
        "Check B"
    )
    assert report.rstrip().endswith("=" * 55)


def test_report_with_only_listings_to_check():

    report = generate_report([], [scored(make_listing(title="Check B"), 60)])

    assert "No matching listings found." not in report
    assert "Check B" in report


def test_report_without_check_listings_is_unchanged():

    report = generate_report([scored(make_listing(title="Match A"), 70)])

    assert "TO CHECK" not in report
    assert "Listings to check" not in report


# ---------------------------------------------------------------------------
# main(): which listings reach the report
# ---------------------------------------------------------------------------

@pytest.fixture
def db_env(tmp_path, monkeypatch, profile):

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "pref_test.db")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "load_search_profile", lambda: profile)

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen in dry run.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    db_manager.initialize_database()


def add(listing_id, **changes):
    data = make_listing(**changes)
    db_manager.save_listing(Listing(
        source="test",
        source_listing_id=listing_id,
        title=data["title"],
        price=data["price"],
        district=data["district"],
        neighborhood=data["neighborhood"],
        room_type=data["room_type"],
        furnished=None if data["furnished"] is None else bool(data["furnished"]),
        building_age=data["building_age"],
        metro_walking_minutes=data["metro_walking_minutes"],
        listing_url=data["listing_url"]
    ))


def test_main_reports_matches_and_listings_to_check(db_env, capsys):

    add("1", title="Furnished with metro")
    add("2", title="Furnished no metro", metro_walking_minutes=None)
    add("3", title="Unfurnished cheap no metro", furnished=0, price=30000,
        metro_walking_minutes=None)
    add("4", title="Unfurnished too expensive", furnished=0, price=38000,
        metro_walking_minutes=None)
    add("5", title="Furnished unknown", furnished=None,
        metro_walking_minutes=None)

    assert main.main() == 0

    output = capsys.readouterr().out
    report = output[output.index("GENERATED REPORT"):]

    assert "To check (metro distance unknown): 2" in output
    assert "Matching listings: 1" in report
    assert "Listings to check: 2" in report

    matches, to_check = report.split("TO CHECK")
    assert "Furnished with metro" in matches
    assert "Furnished no metro" in to_check
    assert "Unfurnished cheap no metro" in to_check
    assert "Unfurnished too expensive" not in report
    assert "Furnished unknown" not in report

    # Furnished ranks above unfurnished in the same section.
    assert to_check.index("Furnished no metro") < to_check.index(
        "Unfurnished cheap no metro"
    )


@pytest.mark.parametrize("value, shown", [
    (1, "Furnished: Yes"),
    (True, "Furnished: Yes"),
    (0, "Furnished: No"),
    (False, "Furnished: No"),
    (None, "Furnished: Unknown"),
])
def test_report_shows_furnished_as_yes_no(value, shown):

    report = generate_report([scored(make_listing(furnished=value), 70)])

    assert shown in report
