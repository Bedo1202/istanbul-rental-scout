
import pytest

from processing.normalizer import (
    MAX_OPTIONAL_INT,
    MAX_PRICE,
    normalize_listing,
    parse_furnished,
    parse_optional_int,
    parse_price
)


@pytest.fixture
def json_record():
    """Turkish field names, formatted price (as in sample JSON)."""

    return {
        "ilan_no": "TEST1001",
        "baslik": "Kadikoy 2+1 Esyali Daire",
        "fiyat": "27.500 TL",
        "ilce": "Kadikoy",
        "oda_sayisi": "2+1",
        "esyali": "Eşyalı",
        "url": "https://example.com/listing/TEST1001",
        "mahalle": "Moda",
        "bina_yasi": 5,
        "metro_distance": 8
    }


@pytest.fixture
def csv_record():
    """All values are strings (as produced by csv.DictReader)."""

    return {
        "ilan_no": "TEST2001",
        "baslik": "Kartal 2+1 Esyali Daire",
        "fiyat": "28500",
        "ilce": "Kartal",
        "oda_sayisi": "2+1",
        "esyali": "Esyali",
        "url": "https://example.com/2001",
        "mahalle": "Atalar",
        "bina_yasi": "6",
        "metro_distance": "7"
    }


# 1. Full record normalization

def test_json_record_is_normalized(json_record):

    listing = normalize_listing(json_record, "json_import")

    assert listing.source == "json_import"
    assert listing.source_listing_id == "TEST1001"
    assert listing.price == 27500
    assert listing.furnished is True
    assert listing.building_age == 5
    assert listing.metro_walking_minutes == 8
    assert listing.get_unique_key() == "json_import:TEST1001"


def test_csv_string_numbers_become_integers(csv_record):

    listing = normalize_listing(csv_record, "csv_import")

    assert listing.price == 28500
    assert listing.building_age == 6
    assert listing.metro_walking_minutes == 7


@pytest.mark.parametrize("field", [
    "ilan_no", "baslik", "fiyat", "ilce", "oda_sayisi", "url"
])
def test_missing_required_field_raises(json_record, field):

    del json_record[field]

    with pytest.raises(ValueError, match="Missing required fields"):
        normalize_listing(json_record, "json_import")


# 2. Whitespace handling (C4)

def test_whitespace_only_required_field_is_missing(json_record):

    json_record["baslik"] = "   "

    with pytest.raises(ValueError, match="title"):
        normalize_listing(json_record, "json_import")


def test_string_values_are_stripped(json_record):

    json_record["ilce"] = "  Kadikoy "
    json_record["mahalle"] = " Moda  "

    listing = normalize_listing(json_record, "json_import")

    assert listing.district == "Kadikoy"
    assert listing.neighborhood == "Moda"


# 3. Price parsing (C3)

@pytest.mark.parametrize("value, expected", [
    (27500, 27500),
    (27500.0, 27500),
    ("27500", 27500),
    ("27.500", 27500),
    ("27.500 TL", 27500),
    ("27.500TL", 27500),
    ("₺27.500", 27500),
    ("1.250.000 TL", 1250000),
    (" 28500 ", 28500)
])
def test_valid_prices_are_parsed(value, expected):

    assert parse_price(value) == expected


@pytest.mark.parametrize("value", [-5000, "-5000", "-27.500 TL"])
def test_negative_prices_are_rejected(value):

    with pytest.raises(ValueError):
        parse_price(value)


@pytest.mark.parametrize("value", [0, 0.0, "0", "0 TL"])
def test_zero_prices_are_rejected(value):

    with pytest.raises(ValueError):
        parse_price(value)


@pytest.mark.parametrize("value", [
    "27.500,50 TL",
    "27500,50",
    "27,500",
    "27.50"
])
def test_decimal_comma_and_ambiguous_prices_are_rejected(value):
    """Previously "27.500,50 TL" became 2750050."""

    with pytest.raises(ValueError):
        parse_price(value)


@pytest.mark.parametrize("value", [
    27500.5, True, "abc", "TL", "", None, [27500]
])
def test_other_malformed_prices_are_rejected(value):

    with pytest.raises(ValueError):
        parse_price(value)


# 3a. Strict price format (C2 regression)

@pytest.mark.parametrize("value, expected", [
    ("27 500", 27500),
    ("27 500 TL", 27500),
    ("27 500 TL", 27500),
    ("1 250 000", 1250000),
    ("TL 27.500", 27500),
    ("27.500 try", 27500),
    ("27.500 ₺", 27500)
])
def test_strict_valid_price_formats(value, expected):

    assert parse_price(value) == expected


@pytest.mark.parametrize("value", [
    "25000 30000",    # two numbers glued into one
    "1 2",
    "1tl000",         # currency marker inside the number
    "27.500 TL 30.000 TL",
    "25.000-30.000",
    "27.500 TL/ay",
    "27.500 USD",
    "0.500 TL",       # leading zero group is ambiguous
    "027.500",
    "1.250 000",      # mixed separators
    "27.5000",
    "２７５００",       # full-width digits (non-ASCII)
    "٢٧٥٠٠",          # Arabic-Indic digits (non-ASCII)
    "27.500 TL TL"
])
def test_glued_and_non_ascii_prices_are_rejected(value):

    # Must be rejected by the format check itself, not merely by the
    # upper price bound (e.g. "25000 30000" glued would exceed it).
    with pytest.raises(ValueError, match="Invalid price"):
        parse_price(value)


# 3b. Price upper bound (C1 regression)

def test_maximum_price_is_accepted():

    assert parse_price(MAX_PRICE) == MAX_PRICE


@pytest.mark.parametrize("value", [
    MAX_PRICE + 1,
    "99999999999999999999",
    "10.000.001 TL",
    10 ** 20,
    1e20
])
def test_excessive_prices_are_rejected(value):

    with pytest.raises(ValueError, match="exceeds maximum"):
        parse_price(value)


def test_malformed_price_rejects_whole_listing(json_record):

    json_record["fiyat"] = "27.500,50 TL"

    with pytest.raises(ValueError, match="Invalid price"):
        normalize_listing(json_record, "json_import")


# 4. Optional integer fields (C1, C2)

@pytest.mark.parametrize("value, expected", [
    (8, 8),
    (0, 0),
    ("7", 7),
    (" 12 ", 12),
    (10.0, 10),
    (None, None),
    ("8 dk", None),
    ("abc", None),
    ("7.5", None),
    (7.5, None),
    (-1, None),
    ("-1", None),
    (True, None),
    ("٣", None)
])
def test_parse_optional_int(value, expected):

    assert parse_optional_int(value) == expected


@pytest.mark.parametrize("value", [
    MAX_OPTIONAL_INT + 1,
    "99999999999999999999",
    10 ** 20,
    1e20
])
def test_excessive_optional_ints_become_none(value):

    assert parse_optional_int(value) is None


def test_optional_int_maximum_is_inclusive():

    assert parse_optional_int(MAX_OPTIONAL_INT) == MAX_OPTIONAL_INT
    assert parse_optional_int(5, maximum=4) is None


def test_huge_building_age_becomes_none(json_record):

    json_record["bina_yasi"] = "99999999999999999999"

    listing = normalize_listing(json_record, "json_import")

    assert listing.building_age is None


def test_invalid_metro_distance_becomes_none(json_record):

    json_record["metro_distance"] = "8 dk"

    listing = normalize_listing(json_record, "json_import")

    assert listing.metro_walking_minutes is None


def test_negative_building_age_becomes_none(json_record):

    json_record["bina_yasi"] = -3

    listing = normalize_listing(json_record, "json_import")

    assert listing.building_age is None


# 5. Furnished parsing (unchanged behaviour)

@pytest.mark.parametrize("value, expected", [
    ("Eşyalı", True),
    ("Esyali", True),
    ("evet", True),
    (True, True),
    ("Hayır", False),
    ("esyasiz", False),
    (False, False),
    ("belki", None),
    (None, None)
])
def test_parse_furnished(value, expected):

    assert parse_furnished(value) is expected


# 6. Turkish furnished spellings (Sprint 2 regression)
#
# Before the fix, parse_furnished used str.lower(). Python lowercases
# "I" to "i" (not Turkish "ı"), so "EŞYALI".lower() == "eşyali", which
# matched neither "eşyalı" nor "esyali" and returned None. The filter
# then sent the listing to REVIEW instead of MATCH.

@pytest.mark.parametrize("value", [
    "EŞYALI", "Eşyalı", "eşyalı", "Esyali", "ESYALI",
    "esyali", "Esyalı", "Eşyali", "  EŞYALI  ", "EVET", "Evet"
])
def test_turkish_furnished_spellings_are_true(value):

    assert parse_furnished(value) is True


@pytest.mark.parametrize("value", [
    "EŞYASIZ", "Eşyasız", "eşyasız", "Esyasiz", "ESYASIZ",
    "HAYIR", "Hayır", "hayir"
])
def test_turkish_unfurnished_spellings_are_false(value):

    assert parse_furnished(value) is False


@pytest.mark.parametrize("value", ["Kısmen eşyalı", "belki", "", "   "])
def test_unknown_furnished_values_stay_none(value):

    assert parse_furnished(value) is None


def test_uppercase_turkish_listing_is_match_with_full_location(json_record):

    from analysis.filter_engine import evaluate_listing
    from analysis.scoring_engine import score_listing
    from dataclasses import asdict

    json_record["ilce"] = "ÜSKÜDAR"
    json_record["esyali"] = "EŞYALI"

    listing = asdict(normalize_listing(json_record, "json_import"))

    profile = {
        "budget": {"min": 20000, "max": 30000},
        "locations": ["Kadikoy", "Uskudar"],
        "rooms": "2+1",
        "furnished": True,
        "transport": {"maximum_walking_minutes": 15},
        "scoring": {
            "price": 35, "location": 30, "transport": 20,
            "building": 10, "listing_quality": 5
        }
    }

    assert listing["furnished"] is True
    assert evaluate_listing(listing, profile)["status"] == "MATCH"
    assert score_listing(listing, profile)["breakdown"]["location"] == 100


# 7. Non-scalar field values (C4 regression)
#
# Before the fix, a list/dict title or district was stored as text such
# as "{'x': 1}", and a list neighborhood reached SQLite and was reported
# as a database failure (ProgrammingError) instead of invalid data.

@pytest.mark.parametrize("field, value", [
    ("baslik", {"x": 1}),
    ("ilce", ["Kadikoy"]),
    ("ilan_no", ["A1"]),
    ("oda_sayisi", {"rooms": "2+1"}),
    ("url", ["https://example.com"]),
    ("ilce", True)
])
def test_non_scalar_required_field_is_rejected(json_record, field, value):

    json_record[field] = value

    with pytest.raises(ValueError, match="Invalid field types"):
        normalize_listing(json_record, "json_import")


def test_invalid_type_message_does_not_expose_value(json_record):

    json_record["baslik"] = {"secret": "PRIVATE_VALUE"}

    with pytest.raises(ValueError) as error:
        normalize_listing(json_record, "json_import")

    assert "PRIVATE_VALUE" not in str(error.value)
    assert "title (dict)" in str(error.value)


@pytest.mark.parametrize("value", [["Moda"], {"name": "Moda"}, True])
def test_non_scalar_neighborhood_becomes_none(json_record, value):

    json_record["mahalle"] = value

    listing = normalize_listing(json_record, "json_import")

    assert listing.neighborhood is None


def test_numeric_neighborhood_is_stored_as_text(json_record):

    json_record["mahalle"] = 5

    listing = normalize_listing(json_record, "json_import")

    assert listing.neighborhood == "5"


# 8. Canonical listing IDs (C6 regression)
#
# Before the fix, str(1001.0) == "1001.0" while str(1001) == "1001", so
# the same listing produced two deduplication keys and two database rows.

@pytest.mark.parametrize("value, expected", [
    (1001, "1001"),
    (1001.0, "1001"),
    ("1001", "1001"),
    (" 1001 ", "1001"),
    (1001.5, "1001.5"),
    ("TEST1001", "TEST1001")
])
def test_listing_id_is_canonical(json_record, value, expected):

    json_record["ilan_no"] = value

    listing = normalize_listing(json_record, "json_import")

    assert listing.source_listing_id == expected
