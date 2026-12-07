"""
emlakjet.com rental listings scraper.

Search pages (one per district) carry schema.org RealEstateListing
data (JSON-LD): id, title, price, url, room type and location.
Furnished status and building age are only on the listing page, so a
listing page is opened only for search results that already pass the
price, room type and district checks of the search profile.

Seller names and phone numbers are never read.
Output records use the normalizer's Turkish field names.
"""

import json
import re
from html.parser import HTMLParser

from analysis.filter_engine import normalize_room_type, normalize_text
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


def search_url(district):
    """'Uskudar' / 'Üsküdar' -> .../kiralik-daire/istanbul-uskudar/"""

    slug = re.sub(r"[^a-z0-9]+", "-", normalize_text(district)).strip("-")

    return f"{BASE_URL}/kiralik-daire/istanbul-{slug}/"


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


def scrape(profile, fetcher, max_details=30, log=print):
    """
    Scrape the first search page of every profile district and the
    listing pages of matching candidates (within the budget first, then
    those up to WATCH_MARGIN above it).

    Returns {"records": [...], "stopped": reason or None}.
    Records collected before a stop are kept.
    """

    candidates = []
    stopped = None

    for district in profile["locations"]:
        url = search_url(district)

        try:
            listings = parse_search_page(fetcher.fetch(url))

        except PageNotFound:
            log(f"{district}: search page not found, skipped")
            continue

        except ScrapeStopped as error:
            stopped = str(error)
            break

        matches = [
            item for item in listings
            if is_candidate(item, profile, margin=WATCH_MARGIN)
        ]
        in_budget = sum(is_candidate(item, profile) for item in matches)
        log(
            f"{district}: {len(listings)} listings, {in_budget} candidates, "
            f"{len(matches) - in_budget} watched above budget"
        )

        known = {item["ilan_no"] for item in candidates}
        candidates.extend(m for m in matches if m["ilan_no"] not in known)

    # Listing pages for in-budget candidates are opened first.
    candidates.sort(key=lambda item: not is_candidate(item, profile))

    records = []

    for listing in candidates:

        if stopped is None and len(records) < max_details:
            try:
                listing.update(parse_detail_page(fetcher.fetch(listing["url"])))

            except PageNotFound:
                log(f"{listing['ilan_no']}: listing removed, skipped")
                continue

            except ScrapeStopped as error:
                stopped = str(error)

        # Over the detail limit or after a stop the listing is still
        # saved; it is evaluated as REVIEW (furnished unknown).
        records.append(listing)

    return {"records": records, "stopped": stopped}
