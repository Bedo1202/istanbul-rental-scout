
import os
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "rental_scout.db"

# Optional override, e.g. to run the application against a scratch database.
DB_PATH_ENV_VAR = "RENTAL_SCOUT_DB_PATH"


def resolve_db_path():
    """Return the database path from the environment or the default."""

    override = os.getenv(DB_PATH_ENV_VAR, "").strip()

    if override:
        return Path(override).expanduser()

    return DEFAULT_DB_PATH


DB_PATH = resolve_db_path()

# Columns added after the first release, created in older databases.
ADDED_COLUMNS = {
    "nearest_station": "TEXT",
    "last_seen_at": "TIMESTAMP",
    "latitude": "REAL",
    "longitude": "REAL",
}

# Fields of a stored listing that a newer record may update. A missing
# value (None) in the newer record never clears a stored one.
UPDATABLE_FIELDS = (
    "title", "district", "neighborhood", "room_type", "furnished",
    "building_age", "listing_url",
)


def get_connection():
    """Create a connection to the SQLite database."""

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    return connection


def initialize_database():
    """Create database tables if they do not exist."""

    connection = get_connection()

    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                source_listing_id TEXT NOT NULL,
                title TEXT NOT NULL,
                price INTEGER NOT NULL,
                district TEXT NOT NULL,
                neighborhood TEXT,
                room_type TEXT NOT NULL,
                furnished INTEGER,
                building_age INTEGER,
                metro_walking_minutes INTEGER,
                nearest_station TEXT,
                listing_url TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                latitude REAL,
                longitude REAL,
                UNIQUE(source, source_listing_id)
            )
        """)

        # Databases created before the column existed.
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(listings)")
        }

        for column, column_type in ADDED_COLUMNS.items():
            if column not in columns:
                connection.execute(
                    f"ALTER TABLE listings ADD COLUMN {column} {column_type}"
                )

        # Listings stored before last_seen_at existed: seen when created.
        connection.execute("""
            UPDATE listings SET last_seen_at = created_at
            WHERE last_seen_at IS NULL
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                price INTEGER NOT NULL,
                recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (listing_id)
                REFERENCES listings(id)
            )
        """)

        # Listings deleted from the panel: never reported or shown as
        # active again (the row stays, so a later import of the same
        # listing number does not bring it back).
        connection.execute("""
            CREATE TABLE IF NOT EXISTS hidden_listings (
                listing_id INTEGER PRIMARY KEY,
                hidden_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (listing_id) REFERENCES listings(id)
            )
        """)

        connection.commit()

    finally:
        connection.close()


def save_listing(listing):
    """
    Insert a new listing or update an existing listing.
    Record price changes in price_history.

    For an existing listing the price and the details the record
    carries (title, furnished status, ...) are updated; fields missing
    from the record keep their stored value. A missing metro walking
    time (with its station) is filled in, never overwritten. Every save
    records the listing as seen now (last_seen_at).

    Returns "inserted", "price_updated", "details_updated" or
    "unchanged".
    """

    connection = get_connection()

    try:
        existing = connection.execute("""
            SELECT *
            FROM listings
            WHERE source = ? AND source_listing_id = ?
        """, (
            listing.source,
            listing.source_listing_id
        )).fetchone()

        # New listing
        if existing is None:

            # last_seen_at is set here: in a database migrated with
            # ALTER TABLE the column has no default and would stay NULL,
            # hiding the new listing as "not seen for 14+ days".
            cursor = connection.execute("""
                INSERT INTO listings (
                    source,
                    source_listing_id,
                    title,
                    price,
                    district,
                    neighborhood,
                    room_type,
                    furnished,
                    building_age,
                    metro_walking_minutes,
                    nearest_station,
                    listing_url,
                    latitude,
                    longitude,
                    last_seen_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    CURRENT_TIMESTAMP
                )
            """, (
                listing.source,
                listing.source_listing_id,
                listing.title,
                listing.price,
                listing.district,
                listing.neighborhood,
                listing.room_type,
                None if listing.furnished is None else int(listing.furnished),
                listing.building_age,
                listing.metro_walking_minutes,
                getattr(listing, "nearest_station", None),
                listing.listing_url,
                getattr(listing, "latitude", None),
                getattr(listing, "longitude", None)
            ))

            listing_id = cursor.lastrowid

            connection.execute("""
                INSERT INTO price_history (listing_id, price)
                VALUES (?, ?)
            """, (listing_id, listing.price))

            connection.commit()
            return "inserted"

        # Existing listing
        listing_id = existing["id"]
        old_price = existing["price"]

        # Add baseline history for listings created before this feature
        history_exists = connection.execute("""
            SELECT 1
            FROM price_history
            WHERE listing_id = ?
            LIMIT 1
        """, (listing_id,)).fetchone()

        if history_exists is None:
            connection.execute("""
                INSERT INTO price_history (listing_id, price)
                VALUES (?, ?)
            """, (listing_id, old_price))

        if listing.metro_walking_minutes is not None:
            connection.execute("""
                UPDATE listings
                SET metro_walking_minutes = ?, nearest_station = ?
                WHERE id = ? AND metro_walking_minutes IS NULL
            """, (
                listing.metro_walking_minutes,
                getattr(listing, "nearest_station", None),
                listing_id
            ))

        # Coordinates, like the metro time, are filled in, never changed.
        if getattr(listing, "latitude", None) is not None:
            connection.execute("""
                UPDATE listings SET latitude = ?, longitude = ?
                WHERE id = ? AND latitude IS NULL
            """, (listing.latitude, listing.longitude, listing_id))

        connection.execute("""
            UPDATE listings SET last_seen_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (listing_id,))

        changes = changed_details(existing, listing)

        for field, value in changes.items():
            # Field names come from UPDATABLE_FIELDS, never from input.
            connection.execute(
                f"UPDATE listings SET {field} = ? WHERE id = ?",
                (value, listing_id)
            )

        # Check for price change
        if listing.price != old_price:

            connection.execute("""
                UPDATE listings
                SET price = ?
                WHERE id = ?
            """, (listing.price, listing_id))

            connection.execute("""
                INSERT INTO price_history (listing_id, price)
                VALUES (?, ?)
            """, (listing_id, listing.price))

            connection.commit()
            return "price_updated"

        connection.commit()
        return "details_updated" if changes else "unchanged"

    finally:
        connection.close()


def changed_details(stored, listing):
    """
    {field: new value} for the details of `listing` that differ from the
    stored row. Missing values (None) are not changes.
    """

    changes = {}

    for field in UPDATABLE_FIELDS:
        value = getattr(listing, field, None)

        if value is None:
            continue

        if value != stored[field]:
            changes[field] = value

    return changes


def get_all_listings(seen_within_days=None, hidden=False):
    """
    Retrieve saved listings. With seen_within_days, only those seen in
    an import within that many days; older ones were probably removed
    from the site.

    hidden: False (default) leaves out listings deleted from the panel,
    True returns only those, None returns both.
    """

    conditions = []
    params = []

    if seen_within_days is not None:
        conditions.append("last_seen_at >= datetime('now', ?)")
        params.append(f"-{int(seen_within_days)} days")

    if hidden is not None:
        conditions.append(
            ("" if hidden else "NOT ")
            + "EXISTS (SELECT 1 FROM hidden_listings h "
            "WHERE h.listing_id = listings.id)"
        )

    query = "SELECT * FROM listings"

    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    connection = get_connection()

    try:
        cursor = connection.execute(query + " ORDER BY id", params)

        return [dict(row) for row in cursor.fetchall()]

    finally:
        connection.close()


def set_hidden(listing_ids, hidden=True):
    """
    Delete listings from the panel (hidden=True) or bring them back.
    Unknown ids are ignored. Returns the number of listings changed.
    """

    ids = sorted({int(listing_id) for listing_id in listing_ids})
    changed = 0

    connection = get_connection()

    try:
        for listing_id in ids:
            if hidden:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO hidden_listings (listing_id) "
                    "SELECT id FROM listings WHERE id = ?",
                    (listing_id,)
                )
            else:
                cursor = connection.execute(
                    "DELETE FROM hidden_listings WHERE listing_id = ?",
                    (listing_id,)
                )

            changed += cursor.rowcount

        connection.commit()
        return changed

    finally:
        connection.close()


def get_source_listing_ids(source, with_metro_only=False):
    """
    Return the listing numbers already stored for a source.
    with_metro_only: only those with a known metro walking time.
    """

    query = "SELECT source_listing_id FROM listings WHERE source = ?"

    if with_metro_only:
        query += " AND metro_walking_minutes IS NOT NULL"

    connection = get_connection()

    try:
        cursor = connection.execute(query, (source,))

        return {row[0] for row in cursor.fetchall()}

    finally:
        connection.close()


def get_price_history(listing_id):
    """Retrieve the price history of a listing."""

    connection = get_connection()

    try:
        cursor = connection.execute("""
            SELECT price, recorded_at
            FROM price_history
            WHERE listing_id = ?
            ORDER BY id
        """, (listing_id,))

        return [dict(row) for row in cursor.fetchall()]

    finally:
        connection.close()
