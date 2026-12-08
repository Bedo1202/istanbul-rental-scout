"""
Rebuild the listing panel from the database without importing, scraping
or notifying anything:

    python src/build_panel.py

Writes data/reports/panel.html. The daily run rebuilds it too. To delete
listings from the panel, open it with `python src/panel_server.py`.
"""

import sys

import main
from database import db_manager
from notifications.panel import write_panel


def run():
    db_manager.initialize_database()

    listings, hidden = main.load_listings()
    path = write_panel(
        listings, main.load_search_profile(), main.REPORTS_DIR, hidden
    )

    print(f"Panel written: {path} ({len(listings)} listings)")
    return 0


if __name__ == "__main__":
    sys.exit(run())
