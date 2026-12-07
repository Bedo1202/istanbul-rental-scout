
from analysis.room_profiles import profile_for_listing
from analysis.text import normalize_text


def clamp(value, minimum=0, maximum=100):
    """Keep a score within a specified range."""
    return max(minimum, min(value, maximum))


def calculate_price_score(price, profile):
    """Calculate price score based on the rental budget."""

    minimum = profile["budget"]["min"]
    maximum = profile["budget"]["max"]

    if maximum <= minimum:
        raise ValueError("Maximum budget must exceed minimum budget.")

    score = (
        (maximum - price) /
        (maximum - minimum)
    ) * 100

    return clamp(score)


def calculate_location_score(district, profile):
    """
    Score preferred districts equally.

    Uses the same Turkish-aware normalization as the filter engine,
    so "Üsküdar", "ÜSKÜDAR" and "Uskudar" are treated as the same
    district in both stages.
    """

    allowed_locations = [
        normalize_text(location)
        for location in profile["locations"]
    ]

    if normalize_text(district) in allowed_locations:
        return 100

    return 0


def calculate_transport_score(minutes, profile):
    """
    Score the metro walking time: 100 up to the preferred walk, falling
    linearly to 0 at the maximum. Without a preferred walk the scale
    starts at 0 minutes.

    E.g. preferred 10, maximum 25: 10 min -> 100, 15 -> 66.7, 25 -> 0.
    """

    transport = profile["transport"]
    maximum = transport["maximum_walking_minutes"]
    preferred = transport.get("preferred_walking_minutes") or 0

    if maximum <= 0:
        raise ValueError("Maximum metro walking time must be positive.")

    # A preferred walk at or above the maximum would leave no scale.
    preferred = min(max(preferred, 0), maximum - 1) if maximum > 1 else 0

    if minutes <= preferred:
        return 100.0

    score = ((maximum - minutes) / (maximum - preferred)) * 100

    return clamp(score)


def calculate_building_score(building_age):
    """Score building age using a provisional 30-year scale."""

    if building_age < 0:
        raise ValueError("Building age cannot be negative.")

    score = ((30 - building_age) / 30) * 100

    return clamp(score)


# A home that does not match the furnished preference is worth half.
FURNISHED_MISMATCH_SCORE = 50


def calculate_furnished_score(furnished, profile):
    """
    100 if the listing matches the profile's furnished preference,
    50 if it does not, None if unknown.
    With "furnished": true an unfurnished home gets half the points.
    """

    if furnished is None:
        return None

    if bool(furnished) == profile.get("furnished", True):
        return 100

    return FURNISHED_MISMATCH_SCORE


def calculate_listing_quality(listing):
    """Calculate completeness of listing information."""

    quality_fields = [
        "title",
        "listing_url",
        "neighborhood",
        "building_age",
        "metro_walking_minutes"
    ]

    available_fields = sum(
        1 for field in quality_fields
        if listing.get(field) is not None
        and listing.get(field) != ""
    )

    return (available_fields / len(quality_fields)) * 100


def score_listing(listing, profile):
    """
    Calculate weighted score for a listing.

    The price is scored against the budget of the listing's room type.
    """

    profile = profile_for_listing(listing, profile)

    scores = {
        "price": calculate_price_score(
            listing["price"], profile
        ),
        "location": calculate_location_score(
            listing["district"], profile
        ),
        "transport": None,
        "building": None,
        "listing_quality": calculate_listing_quality(listing)
    }

    weights = profile["scoring"]

    # Missing metro distance is left out, not scored as zero.
    if listing.get("metro_walking_minutes") is not None:
        scores["transport"] = calculate_transport_score(
            listing["metro_walking_minutes"], profile
        )

    # Only scored when the profile gives it a weight.
    if "furnished" in weights:
        scores["furnished"] = calculate_furnished_score(
            listing.get("furnished"), profile
        )

    # Missing building age should not receive zero points.
    if listing.get("building_age") is not None:
        scores["building"] = calculate_building_score(
            listing["building_age"]
        )

    available_weight = sum(
        weights[key]
        for key, value in scores.items()
        if value is not None
    )

    if available_weight == 0:
        raise ValueError("No scoring criteria available.")

    weighted_total = sum(
        scores[key] * weights[key]
        for key in scores
        if scores[key] is not None
    )

    final_score = weighted_total / available_weight

    # Share of the total weight that could be scored, in percent.
    coverage = available_weight / sum(weights[key] for key in scores) * 100

    return {
        "score": round(final_score, 2),
        "coverage": round(coverage, 2),
        "breakdown": scores
    }
