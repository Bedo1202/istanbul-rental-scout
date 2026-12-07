"""
emlakjet.com rental listings scraper.

Search pages (per district, filtered by room type in the URL, several
pages each) carry schema.org RealEstateListing data (JSON-LD): id,
title, price, url, room type and location.
Furnished status and building age are only on the listing page, so a
listing page is opened only for NEW search results that already pass
the price, room type and district checks of the search profile.
Listings already in the database only get their price updated.

Seller names and phone numbers are never read.
Output records use the normalizer's Turkish field names.
"""

import json
import re
from html.parser import HTMLParser

from analysis.room_profiles import room_profiles
from analysis.text import normalize_room_type, normalize_text
from scrapers.polite_fetcher import PageNotFound, ScrapeStopped


SOURCE = "emlakjet"

BASE_URL = "https://www.emlakjet.com"

LD_JSON_PATTERN = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
    re.S
)

LISTING_ID_PATTERN = re.compile(r"-(\d+)/?$")

FIRST_INT_PATTERN = re.compile(r"\d+")

# Listings up to 15% above the budget are saved too, so a later price
# drop into the budget can be detected (they are not reported until then).
WATCH_MARGIN = 0.15

DETAIL_FIELDS = {
    "Eşya Durumu": "esyali",
    "Bina Yaşı": "bina_yasi"
}


ROOM_SLUG_PATTERN = re.compile(r"^\d+-\d+$")

NEXT_PAGE_PATTERN = re.compile(r'<link[^>]*rel="next"', re.I)


def room_slug(rooms):
    """'2+1' / '2 + 1' -> '2-1'; None if the format is unknown."""

    slug = normalize_room_type(rooms).replace("+", "-")

    return slug if ROOM_SLUG_PATTERN.match(slug) else None


def search_url(district, rooms=None, page=1):
    """
    ('Üsküdar', '2+1', 2) -> .../kiralik-daire/istanbul-uskudar/2-1?sayfa=2
    Without a known room type the district page is used unfiltered.
    """

    slug = re.sub(r"[^a-z0-9]+", "-", normalize_text(district)).strip("-")
    url = f"{BASE_URL}/kiralik-daire/istanbul-{slug}"

    rooms_part = room_slug(rooms) if rooms else None

    if rooms_part:
        url += f"/{rooms_part}"

    if page > 1:
        url += f"?sayfa={page}"

    return url


def has_next_page(html):
    """True if the search page links to a next page."""

    return bool(NEXT_PAGE_PATTERN.search(html))


def _walk(node, found):
    if isinstance(node, dict):
        if node.get("@type") == "RealEstateListing":
            found.append(node)
        for value in node.values():
            _walk(value, found)

    elif isinstance(node, list):
        for value in node:
            _walk(value, found)


def _split_location(location):
    """'Hasanpaşa Mahallesi, Kadıköy' -> ('Hasanpaşa', 'Kadıköy')"""

    if not location or "," not in location:
        return None, None

    neighborhood, district = (
        part.strip() for part in location.rsplit(",", 1)
    )
    neighborhood = re.sub(r"\s+Mahallesi$", "", neighborhood)

    return neighborhood or None, district or None


def parse_search_page(html):
    """Return the listings on a search page as dictionaries."""

    found = []

    for block in LD_JSON_PATTERN.findall(html):
        try:
            _walk(json.loads(block), found)
        except ValueError:
            continue

    listings = []
    seen = set()

    for item in found:
        url = item.get("url") or ""
        match = LISTING_ID_PATTERN.search(url)
        offer = item.get("offers") or {}

        if not match or match.group(1) in seen:
            continue

        if offer.get("priceCurrency", "TRY") != "TRY":
            continue

        properties = {
            prop.get("name"): prop.get("value")
            for prop in item.get("additionalProperty") or []
            if isinstance(prop, dict)
        }

        neighborhood, district = _split_location(properties.get("Konum"))

        seen.add(match.group(1))
        listings.append({
            "ilan_no": match.group(1),
            "baslik": item.get("name"),
            "fiyat": offer.get("price"),
            "ilce": district,
            "mahalle": neighborhood,
            "oda_sayisi": properties.get("Oda Sayısı"),
            "url": url
        })

    return listings


class _DefinitionListParser(HTMLParser):
    """Collect <dt>label</dt><dd>value</dd> pairs as text."""

    def __init__(self):
        super().__init__()
        self.pairs = {}
        self._tag = None
        self._text = []
        self._label = None

    def handle_starttag(self, tag, attrs):
        if tag in ("dt", "dd"):
            self._tag = tag
            self._text = []

    def handle_endtag(self, tag):
        if tag != self._tag:
            return

        text = " ".join("".join(self._text).split())

        if tag == "dt":
            self._label = text
        elif self._label is not None:
            self.pairs.setdefault(self._label, text)
            self._label = None

        self._tag = None

    def handle_data(self, data):
        if self._tag:
            self._text.append(data)


def parse_detail_page(html):
    """Return furnished status and building age from a listing page."""

    parser = _DefinitionListParser()
    parser.feed(html)

    details = {}

    for label, field in DETAIL_FIELDS.items():
        details[field] = parser.pairs.get(label) or None

    # "31 Ve Üzeri" -> 31, "0 (Yeni)" -> 0. The lower bound is used.
    age = details["bina_yasi"]
    match = FIRST_INT_PATTERN.search(age) if age else None
    details["bina_yasi"] = int(match.group()) if match else None

    return details


def is_candidate(listing, profile, margin=0.0):
    """
    Price, room type and district checks; no page request needed.
    margin=0.15 also accepts prices up to 15% above the budget maximum.
    """

    price = listing.get("fiyat")
    budget = profile["budget"]

    if not isinstance(price, (int, float)) or isinstance(price, bool):
        return False

    if not budget["min"] <= price <= budget["max"] * (1 + margin):
        return False

    if normalize_room_type(listing.get("oda_sayisi")) != normalize_room_type(
        profile["rooms"]
    ):
        return False

    allowed = {normalize_text(item) for item in profile["locations"]}

    return normalize_text(listing.get("ilce")) in allowed


def scrape(
    profile, fetcher, max_details=30, pages=3, known_ids=frozenset(),
    log=print
):
    """
    Scrape up to `pages` search pages per profile district and room
    type (each room type with its own budget) and the listing pages of
    new candidates: within the budget first, then those up to
    WATCH_MARGIN above it.

    known_ids: listing numbers already in the database. Their listing
    page is not opened again; their record only carries the current
    price (the database keeps the other fields).

    New candidates whose listing page could not be opened (detail limit
    reached or the site stopped us) are left out and picked up on a
    later run, so no listing is saved without its details.

    Returns {"records": [...], "stopped": reason or None, "deferred": n}.
    """

    candidates = []
    stopped = None
    seen = set()

    # Each candidate remembers its room profile to order detail requests.
    in_budget = set()

    searches = [
        (district, variant)
        for variant in room_profiles(profile)
        for district in profile["locations"]
    ]

    for district, variant in searches:

        found = 0
        matched = 0

        for page in range(1, max(pages, 1) + 1):
            url = search_url(district, variant.get("rooms"), page)

            try:
                html = fetcher.fetch(url)

            except PageNotFound:
                break

            except ScrapeStopped as error:
                stopped = str(error)
                break

            listings = parse_search_page(html)
            found += len(listings)

            for item in listings:
                if item["ilan_no"] in seen:
                    continue

                # Stored listings always get their current price, even
                # outside the watch range, so price history stays
                # complete (a rise and a later fall are both recorded).
                if (
                    item["ilan_no"] in known_ids
                    or is_candidate(item, variant, margin=WATCH_MARGIN)
                ):
                    seen.add(item["ilan_no"])
                    candidates.append(item)
                    matched += 1

                    if is_candidate(item, variant):
                        in_budget.add(item["ilan_no"])

            if not listings or not has_next_page(html):
                break

        log(
            f"{district} {variant.get('rooms')}: {found} listings, "
            f"{matched} candidates"
        )

        if stopped:
            break

    known = [item for item in candidates if item["ilan_no"] in known_ids]
    new = [item for item in candidates if item["ilan_no"] not in known_ids]

    # Listing pages for in-budget candidates are opened first.
    new.sort(key=lambda item: item["ilan_no"] not in in_budget)

    records = list(known)
    deferred = 0
    opened = 0

    for listing in new:

        if stopped is not None or opened >= max_details:
            deferred += 1
            continue

        opened += 1

        try:
            listing.update(parse_detail_page(fetcher.fetch(listing["url"])))

        except PageNotFound:
            log(f"{listing['ilan_no']}: listing removed, skipped")
            continue

        except ScrapeStopped as error:
            stopped = str(error)
            deferred += 1
            continue

        records.append(listing)

    log(
        f"Known listings (price check only): {len(known)} | "
        f"new with details: {len(records) - len(known)} | "
        f"left for next run: {deferred}"
    )

    return {"records": records, "stopped": stopped, "deferred": deferred}
