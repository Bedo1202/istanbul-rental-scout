"""
Fill in listing coordinates from the processed emlakjet import files.

Coordinates were read from listing pages but not stored before; the
import files kept them. No request is made to any site.

    python scripts/backfill_coordinates.py

Only listings without coordinates are changed.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from analysis.transit import valid_coordinates          # noqa: E402
from database import db_manager                          # noqa: E402
from processing.normalizer import parse_coordinate       # noqa: E402

PROCESSED_DIR = ROOT / "data" / "imports" / "emlakjet" / "processed"


def coordinates_from_files(folder=PROCESSED_DIR):
    """{listing number: (lat, lng)}; later files win."""

    found = {}

    for path in sorted(Path(folder).glob("*.json")):
        for record in json.loads(path.read_text(encoding="utf-8")):
            lat = parse_coordinate(record.get("enlem"))
            lng = parse_coordinate(record.get("boylam"))

            if record.get("ilan_no") and valid_coordinates(lat, lng):
                found[str(record["ilan_no"])] = (lat, lng)

    return found


def backfill(found, source="emlakjet"):
    """Store coordinates for listings without them; return the count."""

    connection = db_manager.get_connection()

    try:
        changed = 0

        for listing_id, (lat, lng) in found.items():
            changed += connection.execute(
                "UPDATE listings SET latitude = ?, longitude = ? "
                "WHERE source = ? AND source_listing_id = ? "
                "AND latitude IS NULL",
                (lat, lng, source, listing_id)
            ).rowcount

        connection.commit()
        return changed

    finally:
        connection.close()


def main():
    db_manager.initialize_database()
    found = coordinates_from_files()
    changed = backfill(found)
    print(f"Coordinates in import files: {len(found)} | stored now: {changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
