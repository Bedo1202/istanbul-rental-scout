"""
Opportunity score (fırsat puanı, 0-100): how good a listing is for the
user's own life, not only for the search rules.

It combines, with weights from the search profile:
- the estimated trip to each destination (full points up to
  good_minutes, none from max_minutes on),
- the price against comparable listings (analysis.market): the same
  price as comparables is 50, market_range_pct below is 100, that much
  above is 0,
- the listing's normal score (budget, building, furnished, ...).

A missing part (no coordinates, too few comparables) is left out and
the others are weighted up; coverage says how much was known.
"""

from analysis.commute import commutes
from analysis.market import compare


DEFAULT_OPPORTUNITY = {
    "market_weight": 25,
    "score_weight": 15,
    "market_range_pct": 20,
    # Shown with a "Fırsat" badge at or above this score.
    "badge_score": 70,
}


def opportunity_settings(profile):
    settings = dict(DEFAULT_OPPORTUNITY)
    settings.update(profile.get("opportunity") or {})
    return settings


def destinations(profile):
    return list(profile.get("destinations") or [])


def trip_points(minutes, destination):
    """100 up to good_minutes, 0 from max_minutes, linear between."""

    good = destination.get("good_minutes", 25)
    worst = destination.get("max_minutes", 70)

    if minutes <= good:
        return 100.0
    if minutes >= worst:        # also when max_minutes <= good_minutes
        return 0.0

    return 100.0 * (worst - minutes) / (worst - good)


def market_points(diff_pct, range_pct):
    if not range_pct or range_pct <= 0:
        range_pct = DEFAULT_OPPORTUNITY["market_range_pct"]

    points = 50.0 - diff_pct / range_pct * 50.0
    return max(0.0, min(100.0, points))


def opportunity(listing, score, profile, index):
    """
    {"score": 0-100 or None, "coverage": %, "trips": {key: commute},
     "market": compare(...) or None, "parts": {name: points}}
    """

    settings = opportunity_settings(profile)
    places = destinations(profile)
    trips = commutes(listing, places)
    market = compare(listing, index)

    parts = {}
    weights = {}

    for place in places:
        trip = trips.get(place["key"])
        weights[place["key"]] = max(0, place.get("weight", 20))
        parts[place["key"]] = (
            None if trip is None else trip_points(trip["minutes"], place)
        )

    weights["market"] = max(0, settings["market_weight"])
    parts["market"] = (
        None if market is None
        else market_points(market["diff_pct"], settings["market_range_pct"])
    )

    weights["score"] = max(0, settings["score_weight"])
    parts["score"] = score

    known = {key: value for key, value in parts.items() if value is not None}
    known_weight = sum(weights[key] for key in known)
    total_weight = sum(weights.values())

    result = {
        "score": None,
        "coverage": round(known_weight / total_weight * 100) if total_weight else 0,
        "trips": trips,
        "market": market,
        "parts": {key: None if v is None else round(v) for key, v in parts.items()},
    }

    if known_weight:
        result["score"] = round(
            sum(known[key] * weights[key] for key in known) / known_weight, 1
        )

    return result
