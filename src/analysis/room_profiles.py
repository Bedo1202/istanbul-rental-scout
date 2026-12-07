"""
Per-room-type search settings.

A profile can search several room types, each with its own budget:

    "room_types": [
        {"rooms": "2+1", "budget": {"min": 20000, "max": 40000}},
        {"rooms": "1+1", "budget": {"min": 10000, "max": 20000}}
    ]

Profiles without "room_types" use the top-level "rooms" and "budget".
Every other setting (locations, furnished, transport, scoring) is
shared by all room types.
"""

from analysis.text import normalize_room_type


def room_profiles(profile):
    """
    Return one complete profile per room type: the shared settings plus
    that room type's "rooms" and "budget".
    """

    entries = profile.get("room_types")

    if not entries:
        return [profile]

    return [
        dict(profile, rooms=entry["rooms"], budget=entry["budget"])
        for entry in entries
    ]


def profile_for_listing(listing, profile):
    """
    The room profile matching the listing's room type.

    A listing whose room type is not searched gets the first room
    profile; the filter then rejects it for its room type.
    """

    variants = room_profiles(profile)
    rooms = normalize_room_type(listing.get("room_type"))

    for variant in variants:
        if normalize_room_type(variant["rooms"]) == rooms:
            return variant

    return variants[0]
