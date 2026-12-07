"""
Price drop alerts.

price_history already records every price change. A listing "dropped"
when its latest recorded price is lower than the one before it.

- Listings that were already reported and dropped again are listed in
  the report's PRICE DROPS section, once per (listing, new price).
- New listings simply show the drop next to their price.
"""

from database import db_manager


def initialize_price_drop_table():
    """Create the table of reported drops if it does not exist."""

    connection = db_manager.get_connection()

    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS price_drop_log (
                listing_id INTEGER NOT NULL,
                price INTEGER NOT NULL,
                reported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (listing_id, price),
                FOREIGN KEY (listing_id) REFERENCES listings(id)
            )
        """)
        connection.commit()

    finally:
        connection.close()


def previous_price(listing_id):
    """The price before the latest change if that change was a drop."""

    history = [
        row["price"] for row in db_manager.get_price_history(listing_id)
    ]

    if len(history) >= 2 and history[-1] < history[-2]:
        return history[-2]

    return None


def annotate_price_drops(items):
    """Return copies of the items with "previous_price" where it dropped."""

    annotated = []

    for item in items:
        listing_id = item["listing"].get("id")
        previous = None if listing_id is None else previous_price(listing_id)

        if previous is not None:
            item = dict(item, previous_price=previous)

        annotated.append(item)

    return annotated


def _reported_drops():
    initialize_price_drop_table()

    connection = db_manager.get_connection()

    try:
        return {
            (row["listing_id"], row["price"])
            for row in connection.execute(
                "SELECT listing_id, price FROM price_drop_log"
            )
        }

    finally:
        connection.close()


def find_unreported_drops(items):
    """Items with a price drop that has not been reported yet."""

    reported = _reported_drops()

    return [
        item for item in items
        if item.get("previous_price") is not None
        and (item["listing"]["id"], item["listing"]["price"]) not in reported
    ]


def mark_price_drops_reported(items):
    """Record reported drops so they are not reported again."""

    initialize_price_drop_table()

    connection = db_manager.get_connection()

    try:
        for item in items:
            connection.execute(
                "INSERT OR IGNORE INTO price_drop_log (listing_id, price) "
                "VALUES (?, ?)",
                (item["listing"]["id"], item["listing"]["price"])
            )

        connection.commit()

    finally:
        connection.close()
