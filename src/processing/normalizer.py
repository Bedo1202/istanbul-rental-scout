
import re

from analysis.text import normalize_text
from analysis.transit import nearest_station, station_label, valid_coordinates
from models.listing import Listing


# Strict, anchored price format. The whole string must match:
# - an optional currency marker before or after the amount (₺, TL, TRY)
# - the amount as plain ASCII digits ("27500"), or thousands groups that
#   consistently use one separator: dot ("27.500") or space ("27 500").
# Anything else (glued numbers, decimals, signs, non-ASCII digits) is
# rejected. [0-9] is used instead of \d so only ASCII digits match.
PRICE_PATTERN = re.compile(
    r"""
    ^\s*
    (?:(?:₺|tl|try)\s*)?
    (?P<amount>
        [0-9]+
      | [1-9][0-9]{0,2}(?:\.[0-9]{3})+
      | [1-9][0-9]{0,2}(?:[ \u00a0\u202f][0-9]{3})+
    )
    \s*(?:₺|tl|try)?
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE
)

# Upper bounds keep implausible values out of the database and well
# below SQLite's 64-bit INTEGER limit (larger values raise OverflowError).
MAX_PRICE = 10_000_000
MAX_OPTIONAL_INT = 10_000

# Furnished keywords in normalize_text form (lowercase ASCII,
# Turkish characters folded: "eşyalı" -> "esyali", "hayır" -> "hayir").
# Alternative field names that may contain the listing identifier.
# Also used by pipeline.ingestion for error reports.
LISTING_ID_FIELDS = ("source_listing_id", "listing_id", "id", "ilan_no")

FURNISHED_TRUE = {"evet", "esyali", "furnished", "yes", "true"}
FURNISHED_FALSE = {"hayir", "esyasiz", "unfurnished", "no", "false"}


def is_scalar(value):
    """Return True for text and numbers (booleans excluded)."""

    return (
        isinstance(value, (str, int, float))
        and not isinstance(value, bool)
    )


def normalize_listing_id(value):
    """
    Convert a listing identifier into its canonical text form.

    Whole-number floats lose their ".0" so that 1001, 1001.0 and "1001"
    produce the same deduplication key. Without this, a source that
    switches between integer and float IDs would create duplicates.
    """

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    return str(value)


def get_value(data, *keys):
    """
    Find the first available value from alternative field names.

    Strings are stripped; empty or whitespace-only strings
    are treated as missing.
    """

    for key in keys:
        value = data.get(key)

        if isinstance(value, str):
            value = value.strip()

        if value is not None and value != "":
            return value

    return None


def parse_price(value):
    """
    Convert a price into a positive integer.

    Malformed prices raise ValueError instead of being converted
    into a wrong value: negative, zero, fractional and
    decimal-comma prices (e.g. "27.500,50") are rejected.
    """

    if isinstance(value, bool):
        raise ValueError(f"Invalid price: {value}")

    if isinstance(value, int):
        price = value

    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"Invalid price: {value}")

        price = int(value)

    elif isinstance(value, str):
        match = PRICE_PATTERN.match(value)

        if match is None:
            raise ValueError(f"Invalid price: {value}")

        price = int(re.sub(r"[^0-9]", "", match.group("amount")))

    else:
        raise ValueError(f"Invalid price: {value}")

    if price <= 0:
        raise ValueError(f"Price must be positive: {value}")

    if price > MAX_PRICE:
        raise ValueError(f"Price exceeds maximum of {MAX_PRICE}: {value}")

    return price


def parse_optional_int(value, maximum=MAX_OPTIONAL_INT):
    """
    Convert an optional numeric field into a non-negative integer.

    Returns None for missing, unparseable, fractional, negative or
    excessively large values, so the listing is marked for review
    instead of crashing the filtering, scoring or database stages.
    """

    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, int):
        number = value

    elif isinstance(value, float):
        if not value.is_integer():
            return None

        number = int(value)

    elif isinstance(value, str):
        text = value.strip()

        if not (text.isascii() and text.isdigit()):
            return None

        number = int(text)

    else:
        return None

    if number < 0 or number > maximum:
        return None

    return number


def parse_furnished(value):
    """
    Convert furnished information into True, False or None.

    Text is normalized with the filter engine's Turkish-aware
    normalize_text, so "EŞYALI", "Eşyalı", "Esyalı" and "esyali"
    all become "esyali". (str.lower() turns "I" into "i", not "ı",
    so "EŞYALI".lower() == "eşyali" matched neither spelling.)
    """

    if isinstance(value, bool):
        return value

    if not isinstance(value, str):
        return None

    value = normalize_text(value)

    if value in FURNISHED_TRUE:
        return True

    if value in FURNISHED_FALSE:
        return False

    return None


def normalize_listing(raw_data, source):
    """Convert raw listing data into the standard Listing model."""

    listing_id = get_value(raw_data, *LISTING_ID_FIELDS)

    title = get_value(raw_data, "title", "baslik")
    price = get_value(raw_data, "price", "fiyat")
    district = get_value(raw_data, "district", "ilce")
    room_type = get_value(raw_data, "room_type", "rooms", "oda_sayisi")
    listing_url = get_value(raw_data, "listing_url", "url", "link")

    required_fields = {
        "listing_id": listing_id,
        "title": title,
        "price": price,
        "district": district,
        "room_type": room_type,
        "listing_url": listing_url
    }

    missing_fields = [
        field for field, value in required_fields.items()
        if value is None
    ]

    if missing_fields:
        raise ValueError(
            f"Missing required fields: {missing_fields}"
        )

    # Lists, dicts and booleans are not valid values for these fields.
    # Rejecting them here reports the record as invalid data instead of
    # a database error (or storing text such as "{'x': 1}").
    invalid_types = [
        f"{field} ({type(value).__name__})"
        for field, value in required_fields.items()
        if not is_scalar(value)
    ]

    if invalid_types:
        raise ValueError(
            f"Invalid field types: {invalid_types}"
        )

    neighborhood = get_value(raw_data, "neighborhood", "mahalle")

    metro_minutes = parse_optional_int(
        get_value(raw_data, "metro_walking_minutes", "metro_distance")
    )
    station_name = None

    latitude = parse_coordinate(
        get_value(raw_data, "latitude", "lat", "enlem")
    )
    longitude = parse_coordinate(
        get_value(raw_data, "longitude", "lng", "lon", "boylam")
    )

    # Coordinates outside Istanbul are wrong data: not stored.
    if not valid_coordinates(latitude, longitude):
        latitude = longitude = None

    # Without a given walking time, estimate it from the coordinates.
    if metro_minutes is None:
        station = nearest_station(latitude, longitude)

        if station is not None:
            metro_minutes = station["minutes"]
            station_name = station_label(station)

    return Listing(
        source=source,
        source_listing_id=normalize_listing_id(listing_id),
        title=str(title),
        price=parse_price(price),
        district=str(district),
        room_type=str(room_type),
        furnished=parse_furnished(
            get_value(raw_data, "furnished", "esyali")
        ),
        listing_url=str(listing_url),
        neighborhood=(
            str(neighborhood) if is_scalar(neighborhood) else None
        ),
        building_age=parse_optional_int(
            get_value(raw_data, "building_age", "bina_yasi")
        ),
        metro_walking_minutes=metro_minutes,
        nearest_station=station_name,
        latitude=latitude,
        longitude=longitude
    )


def parse_coordinate(value):
    """40.99 / "40.99" / "40,99" -> 40.99; anything else -> None."""

    if isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        return float(value)

    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None

    return None
