"""Several room types, each with its own budget (2+1 and 1+1)."""

import json
from pathlib import Path

import pytest

from analysis.filter_engine import evaluate_listing
from analysis.room_profiles import profile_for_listing, room_profiles
from analysis.scoring_engine import calculate_price_score, score_listing
from scrapers import emlakjet
from scrapers.emlakjet import search_url
from scrapers.polite_fetcher import PoliteFetcher


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE = "https://www.emlakjet.com"

PROFILE = {
    "room_types": [
        {"rooms": "2+1",
         "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000}},
        {"rooms": "1+1", "budget": {"min": 10000, "max": 20000}}
    ],
    "furnished": True,
    "furnished_required": False,
    "locations": ["Pendik"],
    "transport": {"maximum_walking_minutes": 15},
    "scoring": {"price": 35, "location": 30, "transport": 20,
                "building": 10, "listing_quality": 5, "furnished": 15}
}


def listing(rooms, price, furnished=1):
    return {
        "id": 1,
        "title": "Daire",
        "price": price,
        "district": "Pendik",
        "neighborhood": "Kurtkoy",
        "room_type": rooms,
        "furnished": furnished,
        "building_age": 10,
        "metro_walking_minutes": 5,
        "listing_url": "https://example.com/1"
    }


# ---------------------------------------------------------------------------
# room_profiles
# ---------------------------------------------------------------------------

def test_profile_without_room_types_is_used_as_is():

    legacy = {"rooms": "2+1", "budget": {"min": 1, "max": 2}}

    assert room_profiles(legacy) == [legacy]


def test_room_types_become_complete_profiles():

    variants = room_profiles(PROFILE)

    assert [v["rooms"] for v in variants] == ["2+1", "1+1"]
    assert variants[1]["budget"]["max"] == 20000
    # Shared settings are kept.
    assert variants[1]["locations"] == ["Pendik"]


@pytest.mark.parametrize("rooms, expected", [
    ("1+1", "1+1"),
    ("1 + 1", "1+1"),
    ("2+1", "2+1"),
    ("3+1", "2+1"),   # not searched: first profile, rejected by room type
])
def test_profile_for_listing(rooms, expected):

    assert profile_for_listing(
        {"room_type": rooms}, PROFILE
    )["rooms"] == expected


# ---------------------------------------------------------------------------
# filter and scoring
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rooms, price, furnished, status", [
    ("1+1", 20000, 1, "MATCH"),
    ("1+1", 20001, 1, "REJECTED"),
    ("1+1", 9999, 1, "REJECTED"),
    ("1+1", 18000, 0, "MATCH"),    # no unfurnished limit for 1+1
    ("2+1", 40000, 1, "MATCH"),
    ("2+1", 36000, 0, "REJECTED"),  # 2+1 unfurnished limit still applies
    ("2+1", 15000, 1, "REJECTED"),  # below the 2+1 minimum
    ("3+1", 30000, 1, "REJECTED"),
])
def test_each_room_type_uses_its_own_budget(rooms, price, furnished, status):

    result = evaluate_listing(listing(rooms, price, furnished), PROFILE)

    assert result["status"] == status


def test_rejection_reasons_per_room_type():

    assert evaluate_listing(listing("1+1", 25000), PROFILE)["reasons"] == [
        "Price outside budget"
    ]
    assert evaluate_listing(listing("3+1", 30000), PROFILE)["reasons"] == [
        "Room type does not match"
    ]


def test_price_score_uses_room_budget():

    one = score_listing(listing("1+1", 15000), PROFILE)
    two = score_listing(listing("2+1", 30000), PROFILE)

    # Both are in the middle of their own budget.
    assert one["breakdown"]["price"] == 50
    assert two["breakdown"]["price"] == 50
    assert one["score"] == two["score"]


def test_price_score_function_unchanged_for_single_budget():

    assert calculate_price_score(
        25000, {"budget": {"min": 20000, "max": 30000}}
    ) == 50


# ---------------------------------------------------------------------------
# scraper
# ---------------------------------------------------------------------------

def ld(listing_id, price, rooms):
    url = f"{BASE}/ilan/daire-{listing_id}"
    return {
        "@type": "RealEstateListing", "name": f"Daire {listing_id}",
        "url": url,
        "offers": {"price": price, "priceCurrency": "TRY"},
        "additionalProperty": [
            {"name": "Konum", "value": "Kurtköy Mahallesi, Pendik"},
            {"name": "Oda Sayısı", "value": rooms}
        ]
    }


def page(*items):
    data = json.dumps({"@graph": list(items)})
    return f'<script type="application/ld+json">{data}</script>'


DETAIL = "<dl><dt>Eşya Durumu</dt><dd>Eşyalı</dd></dl>"


def test_scraper_searches_each_room_type_with_its_budget():

    pages = {
        f"{BASE}/robots.txt": (200, "User-Agent: *\nAllow: /\n"),
        search_url("Pendik", "2+1"): (200, page(
            ld("2001", 25000, "2+1"),     # in 2+1 budget
            ld("2002", 15000, "2+1"),     # below 2+1 minimum
        )),
        search_url("Pendik", "1+1"): (200, page(
            ld("1001", 15000, "1+1"),     # in 1+1 budget
            ld("1002", 22000, "1+1"),     # watched (<= 23000)
            ld("1003", 25000, "1+1"),     # too expensive for 1+1
        )),
    }
    for listing_id in ("2001", "1001", "1002"):
        pages[f"{BASE}/ilan/daire-{listing_id}"] = (200, DETAIL)

    requests = []

    def transport(url, user_agent, timeout=20):
        requests.append(url)
        return pages.get(url, (404, ""))

    fetcher = PoliteFetcher(BASE, transport=transport, sleep=lambda s: None)

    result = emlakjet.scrape(PROFILE, fetcher, log=lambda s: None)

    assert search_url("Pendik", "1+1") in requests
    assert sorted(r["ilan_no"] for r in result["records"]) == [
        "1001", "1002", "2001"
    ]

    # In-budget listings of both room types are opened before watched ones.
    opened = [u.rsplit("-", 1)[1] for u in requests if "/ilan/" in u]
    assert opened[-1] == "1002"


# ---------------------------------------------------------------------------
# The real profile file
# ---------------------------------------------------------------------------

def test_real_profile_has_valid_room_types():

    profile = json.loads(
        (PROJECT_ROOT / "config" / "search_profile.json").read_text(
            encoding="utf-8"
        )
    )

    variants = room_profiles(profile)
    rooms = [v["rooms"] for v in variants]

    # Checks the shape, not the chosen layouts, so editing the profile
    # does not break the suite.
    assert rooms
    assert len(set(rooms)) == len(rooms), "a room layout is listed twice"

    for variant in variants:
        budget = variant["budget"]
        assert 0 < budget["min"] < budget["max"]
        assert budget.get("unfurnished_max", budget["max"]) <= budget["max"]
        assert emlakjet.room_slug(variant["rooms"]) is not None
        assert profile_for_listing(
            {"room_type": variant["rooms"]}, profile
        ) is not None


def test_room_types_take_turns_for_listing_pages():

    # Many 2+1 candidates and one 3+1: with room for two listing pages,
    # the 3+1 still gets one instead of waiting behind every 2+1.
    pages = {
        f"{BASE}/robots.txt": (200, "User-Agent: *\nAllow: /\n"),
        search_url("Pendik", "2+1"): (200, page(*[
            ld(str(2000 + n), 30000, "2+1") for n in range(5)
        ])),
        search_url("Pendik", "3+1"): (200, page(ld("3001", 40000, "3+1"))),
    }
    for listing_id in [str(2000 + n) for n in range(5)] + ["3001"]:
        pages[f"{BASE}/ilan/daire-{listing_id}"] = (200, DETAIL)

    profile = dict(PROFILE, room_types=[
        {"rooms": "2+1", "budget": {"min": 20000, "max": 40000}},
        {"rooms": "3+1", "budget": {"min": 20000, "max": 45000}},
    ])
    requests = []

    def transport(url, user_agent, timeout=20):
        requests.append(url)
        return pages.get(url, (404, ""))

    fetcher = PoliteFetcher(BASE, transport=transport, sleep=lambda s: None)

    result = emlakjet.scrape(profile, fetcher, max_details=2, log=lambda s: None)

    assert sorted(r["ilan_no"] for r in result["records"]) == ["2000", "3001"]
    assert result["deferred"] == 4


def test_cheapest_listing_of_a_room_type_is_opened_first_in_any_district():

    # The district searched last (Pendik) has the cheaper 3+1: with room
    # for one listing page it is opened, not the first district's.
    pages = {
        f"{BASE}/robots.txt": (200, "User-Agent: *\nAllow: /\n"),
        search_url("Kadikoy", "3+1"): (200, page(ld("3001", 44000, "3+1"))),
        search_url("Pendik", "3+1"): (200, page(ld("3002", 30000, "3+1"))),
    }
    for listing_id in ["3001", "3002"]:
        pages[f"{BASE}/ilan/daire-{listing_id}"] = (200, DETAIL)

    profile = dict(PROFILE, locations=["Kadikoy", "Pendik"], room_types=[
        {"rooms": "3+1", "budget": {"min": 20000, "max": 45000}},
    ])

    def transport(url, user_agent, timeout=20):
        return pages.get(url, (404, ""))

    fetcher = PoliteFetcher(BASE, transport=transport, sleep=lambda s: None)

    result = emlakjet.scrape(profile, fetcher, max_details=1, log=lambda s: None)

    assert [r["ilan_no"] for r in result["records"]] == ["3002"]
    assert result["deferred"] == 1


def test_listing_price_key_puts_missing_prices_last():

    items = [{"fiyat": None}, {"fiyat": 30000}, {"fiyat": True}, {"fiyat": 20000}]

    assert [i["fiyat"] for i in sorted(items, key=emlakjet.listing_price_key)] == [
        20000, 30000, None, True
    ]
