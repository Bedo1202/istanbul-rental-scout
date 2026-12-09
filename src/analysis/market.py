"""
How a listing's price compares with similar listings ("emsal").

Comparables are the other listings in the database that are still on
the site: same room type and furnished status, in the same
neighborhood if there are enough of them, otherwise in the district.
A re-posted copy of a flat counts once.

The comparison is relative to what the scraper sees: search pages are
read cheapest first up to a little above the budget, so expensive
listings are under-represented and the median is lower than the whole
market's. "12% below comparables" is still a fair ranking signal.
"""

from statistics import median

from analysis.duplicates import duplicate_key
from analysis.text import normalize_room_type, normalize_text


MIN_COMPARABLES = 4


def _furnished(listing):
    value = listing.get("furnished")
    return None if value is None else bool(value)


def _levels(listing):
    """Comparison groups, most specific first: (key, label)."""

    district = normalize_text(listing.get("district"))
    neighborhood = normalize_text(listing.get("neighborhood"))
    rooms = normalize_room_type(listing.get("room_type"))
    furnished = _furnished(listing)
    furnished_text = {True: "eşyalı", False: "eşyasız", None: ""}[furnished]

    levels = []

    if neighborhood:
        levels.append((
            ("n", district, neighborhood, rooms, furnished),
            f"{listing.get('neighborhood')} {rooms} {furnished_text}".strip(),
        ))
        levels.append((
            ("n", district, neighborhood, rooms),
            f"{listing.get('neighborhood')} {rooms}",
        ))

    levels.append((
        ("d", district, rooms, furnished),
        f"{listing.get('district')} {rooms} {furnished_text}".strip(),
    ))
    levels.append((("d", district, rooms), f"{listing.get('district')} {rooms}"))

    return levels


def _group_keys(listing):
    return [key for key, _ in _levels(listing)]


def _valid_price(price):
    return (
        isinstance(price, (int, float)) and not isinstance(price, bool)
        and price > 0
    )


def market_index(listings):
    """
    {group key: [(duplicate key, price), ...]} over all listings, one
    entry per flat.
    """

    index = {}
    seen = set()

    for listing in listings:
        price = listing.get("price")

        if not _valid_price(price):
            continue

        flat = duplicate_key(listing)

        if flat in seen:
            continue

        seen.add(flat)

        for key in _group_keys(listing):
            index.setdefault(key, []).append((flat, price))

    return index


def compare(listing, index):
    """
    {"median": TL, "count": n, "group": "Esenyalı 2+1 eşyasız",
     "diff_pct": -12.5} (negative = cheaper than comparables), or None
    when no group has MIN_COMPARABLES other flats.
    """

    price = listing.get("price")

    if not _valid_price(price):
        return None

    flat = duplicate_key(listing)

    for key, label in _levels(listing):
        others = [p for f, p in index.get(key, ()) if f != flat]

        if len(others) >= MIN_COMPARABLES:
            middle = median(others)

            return {
                "median": round(middle),
                "count": len(others),
                "group": label,
                "diff_pct": round((price - middle) / middle * 100, 1),
            }

    return None
