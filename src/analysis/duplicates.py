"""
Collapse re-posted listings.

Agents sometimes publish the same flat twice under two listing IDs.
Both rows stay in the database (each has its own price history); only
the report shows them once.

Two listings count as the same flat only if source, title, price,
district, neighborhood and room type are all identical. The title is
part of the key on purpose: two different flats in one building at
the same price should not be merged. Missing a re-post is less harmful
than hiding a real flat.
"""

from analysis.filter_engine import normalize_room_type, normalize_text


def duplicate_key(listing):

    return (
        normalize_text(listing.get("source")),
        " ".join(normalize_text(listing.get("title")).split()),
        listing.get("price"),
        normalize_text(listing.get("district")),
        normalize_text(listing.get("neighborhood")),
        normalize_room_type(listing.get("room_type"))
    )


def collapse_duplicates(scored_items):
    """
    Keep one item per flat, preserving order.

    The kept item is the oldest listing (lowest database id), so a flat
    that was already notified is not reported again when a re-post
    appears. Other copies are attached as item["duplicates"].
    """

    groups = {}

    for item in scored_items:
        groups.setdefault(duplicate_key(item["listing"]), []).append(item)

    collapsed = []
    emitted = set()

    for item in scored_items:
        key = duplicate_key(item["listing"])

        if key in emitted:
            continue

        emitted.add(key)

        members = sorted(
            groups[key],
            key=lambda member: member["listing"].get("id") or 0
        )
        kept = dict(members[0])
        kept["duplicates"] = [member["listing"] for member in members[1:]]
        collapsed.append(kept)

    return collapsed
