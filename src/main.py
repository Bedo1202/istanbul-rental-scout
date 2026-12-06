
import json
from pathlib import Path

from analysis.filter_engine import filter_listings
from analysis.scoring_engine import score_listing

from database.db_manager import get_all_listings

from notifications.report_generator import generate_report
from notifications.notification_manager import (
    get_unnotified_listings,
    mark_listings_notified
)
from notifications.email_notifier import send_email


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_search_profile():
    """Load the user's search preferences."""

    profile_path = (
        PROJECT_ROOT / "config" / "search_profile.json"
    )

    with open(
        profile_path,
        "r",
        encoding="utf-8"
    ) as file:

        return json.load(file)



def process_notifications(scored_listings):

    print("\nNOTIFICATION SYSTEM")
    print("===================")

    new_listings = get_unnotified_listings(
        scored_listings
    )

    print(f"New listings: {len(new_listings)}")

    if not new_listings:
        print("No new listings to notify.")
        return

    report = generate_report(new_listings)

    # DRY RUN: Do not send emails during testing
    print("\nDRY RUN MODE")
    print("============")
    print("Email sending is disabled.")
    print("\nGENERATED REPORT")
    print("================")
    print(report)

    print("\nNotification integration test completed.")



def main():

    print("ISTANBUL RENTAL SCOUT")
    print("=====================")

    # 1. Load search profile
    profile = load_search_profile()

    # 2. Retrieve listings from database
    listings = get_all_listings()

    print(f"\nTotal listings: {len(listings)}")

    # 3. Filter listings
    results = filter_listings(
        listings,
        profile
    )

    print("\nFILTERING RESULTS")
    print("=================")

    for status, items in results.items():
        print(f"{status}: {len(items)}")

    # 4. Score matching listings
    scored_listings = []

    for item in results["MATCH"]:

        listing = item["listing"]

        scoring = score_listing(
            listing,
            profile
        )

        scored_listings.append({
            "listing": listing,
            "scoring": scoring
        })

    # 5. Sort listings by score
    scored_listings.sort(
        key=lambda item: item["scoring"]["score"],
        reverse=True
    )

    print("\nRANKED LISTINGS")
    print("================")

    for rank, item in enumerate(
        scored_listings,
        start=1
    ):

        listing = item["listing"]
        scoring = item["scoring"]

        print(f"\n#{rank} - {listing['title']}")
        print(f"Price: {listing['price']} TL")
        print(f"District: {listing['district']}")
        print(f"Score: {scoring['score']}/100")
        print(f"Data coverage: {scoring['coverage']}%")

        print("\nScore Breakdown:")

        for criterion, value in scoring["breakdown"].items():

            if value is None:
                print(f"{criterion}: N/A")
            else:
                print(f"{criterion}: {value:.2f}")

        print("--------------------")

    # 6. Process email notifications
    process_notifications(scored_listings)

    print("\nSYSTEM COMPLETED")
    print("================")


if __name__ == "__main__":
    main()
