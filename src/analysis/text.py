"""
Text normalization shared by the normalizer, filter, scoring, duplicate
detection and scrapers, so they all compare text the same way.
"""

import unicodedata


def normalize_text(value):
    """Normalize text for reliable comparisons."""

    if value is None:
        return ""

    value = str(value).strip().casefold()

    # Handle Turkish characters
    value = value.replace("ı", "i")

    value = unicodedata.normalize("NFKD", value)

    value = "".join(
        char for char in value
        if not unicodedata.combining(char)
    )

    return value


def normalize_room_type(value):
    """
    Normalize a room type for comparison.

    Listings write the same layout as "2+1", "2 + 1" or "2 +1".
    All whitespace is removed so these compare equal.
    """

    return "".join(normalize_text(value).split())
