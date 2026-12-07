"""
Report rendering: a plain-text report and an HTML report with clickable
links. Both show the same sections:

- PRICE DROPS: already reported listings that became cheaper
- matching listings
- TO CHECK: matches everything, metro distance unknown

Every listing shows its link right below the title, plus its source
and listing number (to search for it on the website).
"""

import html
from datetime import datetime


SECTION_PRICE_DROPS = "PRICE DROPS: already reported, now cheaper"
SECTION_TO_CHECK = "TO CHECK: matches everything, metro distance unknown"


def format_value(value, suffix=""):
    """Format values while handling missing information."""

    if value is None or value == "":
        return "Unknown"

    return f"{value}{suffix}"


def format_metro(listing):
    """
    "12 min" from the source, or "7 min to Kartal (M4), estimate" when it
    was estimated from the listing's coordinates.
    """

    minutes = listing.get("metro_walking_minutes")
    station = listing.get("nearest_station")

    if minutes is None or minutes == "":
        return "Unknown"

    if station:
        return f"{minutes} min to {station}, estimate"

    return f"{minutes} min"


def format_furnished(value):
    """Show furnished status as Yes/No (stored as 1/0 in the database)."""

    if value is None or value == "":
        return "Unknown"

    return "Yes" if value else "No"


def format_listing_reference(listing):
    """'emlakjet #20172041', or None without a listing number."""

    number = listing.get("source_listing_id")

    if not number:
        return None

    source = listing.get("source")

    return f"{source} #{number}" if source else f"#{number}"


def format_price_change(item):
    """'38000 TL (was 42000 TL, -4000 TL)' or the plain price."""

    price = item["listing"].get("price")
    previous = item.get("previous_price")

    if previous is None or price is None or previous <= price:
        return format_value(price, " TL")

    return f"{price} TL (was {previous} TL, -{previous - price} TL)"


def _sorted(items):
    return sorted(
        items,
        key=lambda item: item["scoring"]["score"],
        reverse=True
    )


def _sections(scored_listings, check_listings, price_drops):
    """(title or None, items) in display order, empty sections skipped."""

    sections = []

    if price_drops:
        sections.append((SECTION_PRICE_DROPS, _sorted(price_drops)))

    if scored_listings:
        sections.append((None, _sorted(scored_listings)))

    if check_listings:
        sections.append((SECTION_TO_CHECK, _sorted(check_listings)))

    return sections


def _detail_rows(item):
    listing = item["listing"]
    scoring = item["scoring"]

    return [
        ("Price", format_price_change(item)),
        ("District", format_value(listing.get("district"))),
        ("Neighborhood", format_value(listing.get("neighborhood"))),
        ("Rooms", format_value(listing.get("room_type"))),
        ("Furnished", format_furnished(listing.get("furnished"))),
        ("Building age", format_value(listing.get("building_age"), " years")),
        ("Metro walking", format_metro(listing)),
        ("Score", f"{scoring['score']}/100"),
        ("Data coverage", f"{scoring['coverage']}%"),
    ]


def summary_line(scored_listings, check_listings=(), price_drops=()):
    """One line for notifications and the first line of the report file."""

    parts = [
        f"{len(scored_listings)} new matching listings",
        f"{len(check_listings)} new listings to check"
    ]

    if price_drops:
        parts.append(f"{len(price_drops)} price drops")

    return ", ".join(parts)


def generate_report(scored_listings, check_listings=(), price_drops=()):
    """
    Generate a readable plain-text report.

    Each item: {"listing": {...}, "scoring": {...}} and optionally
    "duplicates" (other copies of the same flat) and "previous_price".
    """

    lines = [
        "=" * 55,
        "ISTANBUL RENTAL SCOUT",
        "PROPERTY SEARCH REPORT",
        "=" * 55,
        f"Generated at: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
        f"Matching listings: {len(scored_listings)}"
    ]

    if check_listings:
        lines.append(f"Listings to check: {len(check_listings)}")

    if price_drops:
        lines.append(f"Price drops: {len(price_drops)}")

    lines.append("-" * 55)

    sections = _sections(scored_listings, check_listings, price_drops)

    if not sections:
        lines.append("No matching listings found.")
        return "\n".join(lines)

    for title, items in sections:

        if title:
            lines += ["", title, "-" * 55]

        for rank, item in enumerate(items, start=1):
            listing = item["listing"]

            lines += ["", f"#{rank} - {listing['title']}"]
            lines.append(f"URL: {format_value(listing.get('listing_url'))}")

            reference = format_listing_reference(listing)
            if reference:
                lines.append(f"Listing: {reference}")

            lines += [f"{label}: {value}" for label, value in _detail_rows(item)]

            # Same flat published again under another listing ID.
            for duplicate in item.get("duplicates", []):
                lines.append(
                    "Also listed as: "
                    f"{format_value(duplicate.get('listing_url'))}"
                )

            lines.append("-" * 55)

    lines += ["", "END OF REPORT", "=" * 55]

    return "\n".join(lines)


def _safe_url(url):
    """Only http(s) links become clickable."""

    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return url

    return None


def _link(url, text):
    safe = _safe_url(url)
    label = html.escape(str(text))

    if safe is None:
        return label

    return (
        f'<a href="{html.escape(safe, quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">{label}</a>'
    )


HTML_STYLE = """
body { font-family: Segoe UI, Arial, sans-serif; max-width: 860px;
       margin: 24px auto; padding: 0 16px; color: #1f2328; }
h1 { font-size: 22px; margin-bottom: 4px; }
h2 { font-size: 17px; margin-top: 28px; border-bottom: 1px solid #d0d7de;
     padding-bottom: 4px; }
.meta { color: #59636e; font-size: 13px; }
.card { border: 1px solid #d0d7de; border-radius: 8px; padding: 12px 16px;
        margin: 12px 0; }
.card h3 { font-size: 16px; margin: 0 0 4px; }
.ref { color: #59636e; font-size: 13px; }
.drop { color: #1a7f37; font-weight: 600; }
table { border-collapse: collapse; margin-top: 8px; font-size: 14px; }
td { padding: 2px 16px 2px 0; vertical-align: top; }
td:first-child { color: #59636e; }
"""


def generate_html_report(scored_listings, check_listings=(), price_drops=()):
    """The same report as HTML: titles and copies are clickable links."""

    summary = summary_line(scored_listings, check_listings, price_drops)

    parts = [
        "<!DOCTYPE html>",
        '<html lang="tr"><head><meta charset="utf-8">',
        "<title>Istanbul Rental Scout</title>",
        f"<style>{HTML_STYLE}</style></head><body>",
        "<h1>Istanbul Rental Scout</h1>",
        f'<p class="meta">{html.escape(summary)} &middot; '
        f"{datetime.now().strftime('%d.%m.%Y %H:%M')}</p>"
    ]

    sections = _sections(scored_listings, check_listings, price_drops)

    if not sections:
        parts.append("<p>No matching listings found.</p>")

    for title, items in sections:

        parts.append(f"<h2>{html.escape(title or 'Matching listings')}</h2>")

        for rank, item in enumerate(items, start=1):
            listing = item["listing"]

            parts.append('<div class="card">')
            parts.append(
                f"<h3>#{rank} &ndash; "
                f"{_link(listing.get('listing_url'), listing.get('title'))}</h3>"
            )

            reference = format_listing_reference(listing)
            if reference:
                parts.append(f'<div class="ref">{html.escape(reference)}</div>')

            parts.append("<table>")

            for label, value in _detail_rows(item):
                css = (
                    ' class="drop"'
                    if label == "Price" and "(was" in value else ""
                )
                parts.append(
                    f"<tr><td>{html.escape(label)}</td>"
                    f"<td{css}>{html.escape(value)}</td></tr>"
                )

            for duplicate in item.get("duplicates", []):
                url = duplicate.get("listing_url")
                parts.append(
                    "<tr><td>Also listed as</td>"
                    f"<td>{_link(url, format_value(url))}</td></tr>"
                )

            parts.append("</table></div>")

    parts.append("</body></html>")

    return "\n".join(parts)
