
from datetime import datetime


def format_value(value, suffix=""):
    """Format values while handling missing information."""

    if value is None or value == "":
        return "Unknown"

    return f"{value}{suffix}"


def format_furnished(value):
    """Show furnished status as Yes/No (stored as 1/0 in the database)."""

    if value is None or value == "":
        return "Unknown"

    return "Yes" if value else "No"


def generate_report(scored_listings, check_listings=()):
    """
    Generate a readable report from scored listings.

    check_listings are shown in a separate section: they match the
    profile except for information the source did not provide
    (metro distance).

    Expected structure:
    [
        {
            "listing": {...},
            "scoring": {...}
        }
    ]
    """

    report_lines = []

    report_lines.append("=" * 55)
    report_lines.append("ISTANBUL RENTAL SCOUT")
    report_lines.append("PROPERTY SEARCH REPORT")
    report_lines.append("=" * 55)

    report_lines.append(
        f"Generated at: {datetime.now().strftime('%d.%m.%Y %H:%M')}"
    )

    report_lines.append(
        f"Matching listings: {len(scored_listings)}"
    )

    if check_listings:
        report_lines.append(
            f"Listings to check: {len(check_listings)}"
        )

    report_lines.append("-" * 55)

    if not scored_listings and not check_listings:
        report_lines.append(
            "No matching listings found."
        )

        return "\n".join(report_lines)

    _append_listings(report_lines, scored_listings)

    if check_listings:
        report_lines.append("")
        report_lines.append(
            "TO CHECK: matches everything, metro distance unknown"
        )
        report_lines.append("-" * 55)
        _append_listings(report_lines, check_listings)

    report_lines.append("")
    report_lines.append("END OF REPORT")
    report_lines.append("=" * 55)

    return "\n".join(report_lines)


def _append_listings(report_lines, scored_listings):
    """Append scored listings, best first."""

    # Sort listings by score
    sorted_listings = sorted(
        scored_listings,
        key=lambda item: item["scoring"]["score"],
        reverse=True
    )

    for rank, item in enumerate(sorted_listings, start=1):

        listing = item["listing"]
        scoring = item["scoring"]

        report_lines.append("")
        report_lines.append(
            f"#{rank} - {listing['title']}"
        )

        report_lines.append(
            f"Price: {format_value(listing.get('price'), ' TL')}"
        )

        report_lines.append(
            f"District: {format_value(listing.get('district'))}"
        )

        report_lines.append(
            f"Neighborhood: {format_value(listing.get('neighborhood'))}"
        )

        report_lines.append(
            f"Rooms: {format_value(listing.get('room_type'))}"
        )

        report_lines.append(
            f"Furnished: {format_furnished(listing.get('furnished'))}"
        )

        report_lines.append(
            f"Building age: {format_value(listing.get('building_age'), ' years')}"
        )

        report_lines.append(
            f"Metro walking: {format_value(listing.get('metro_walking_minutes'), ' min')}"
        )

        report_lines.append(
            f"Score: {scoring['score']}/100"
        )

        report_lines.append(
            f"Data coverage: {scoring['coverage']}%"
        )

        report_lines.append(
            f"URL: {format_value(listing.get('listing_url'))}"
        )

        # Same flat published again under another listing ID.
        for duplicate in item.get("duplicates", []):
            report_lines.append(
                f"Also listed as: {format_value(duplicate.get('listing_url'))}"
            )

        report_lines.append("-" * 55)
