"""
Build config/rail_stations.json: metro (M4, M5, M8) and Marmaray stations
on the Anatolian side, with coordinates, from Wikidata.

    python scripts/update_stations.py

Run it again when a new line or station opens (add the line below).
Only stations Wikidata marks as in use are kept, so lines under
construction are left out until they open. About 15 requests, 6 seconds
apart. Station data: Wikidata (CC0).
"""

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT_ROOT / "config" / "rail_stations.json"

API = "https://www.wikidata.org/w/api.php"
USER_AGENT = "IstanbulRentalScout/0.1 (personal use; low volume)"
DELAY_SECONDS = 6

IN_USE = "Q55654238"            # Wikidata: state of use = in use
RAILWAY_STATION = "Q55488"

# Metro lines whose stations link to the line (P81 "connecting line").
METRO_LINES = {"M4": "Q1880989", "M5": "Q1229371", "M8": "Q5996245"}

# Marmaray stations do not link to the line consistently: found by name.
MARMARAY_STATIONS = [
    "Üsküdar", "Ayrılık Çeşmesi", "Söğütlüçeşme", "Feneryolu", "Göztepe",
    "Erenköy", "Suadiye", "Bostancı", "Küçükyalı", "İdealtepe",
    "Süreyya Plajı", "Maltepe", "Cevizli", "Atalar", "Başak", "Kartal",
    "Yunus", "Pendik", "Kaynarca", "Tersane", "Güzelyalı", "Aydıntepe",
    "İçmeler", "Tuzla",
]

# Anatolian side of Istanbul (south-west and north-east corners).
BOUNDS = {"lat": (40.78, 41.12), "lng": (28.99, 29.45)}

# Same station served by two lines (e.g. Dudullu M5/M8): merged.
MERGE_METERS = 250


def api(params):
    url = API + "?" + urllib.parse.urlencode(
        dict(params, format="json", maxlag=5)
    )
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    for attempt in range(2):
        time.sleep(DELAY_SECONDS)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt:
                raise
            wait = int(error.headers.get("Retry-After") or 60)
            print(f"Rate limited, waiting {wait} s")
            time.sleep(min(wait, 120))


def claim_ids(entity, prop):
    return [
        claim["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
        for claim in entity.get("claims", {}).get(prop, [])
    ]


def coordinates(entity):
    claims = entity.get("claims", {}).get("P625", [])

    if not claims:
        return None

    value = claims[0]["mainsnak"].get("datavalue", {}).get("value")

    return value and (value["latitude"], value["longitude"])


def label(entity):
    labels = entity.get("labels", {})

    return (labels.get("tr") or labels.get("en") or {}).get("value")


def entities(ids):
    found = {}
    ids = sorted(ids)

    for start in range(0, len(ids), 50):
        found.update(api({
            "action": "wbgetentities", "ids": "|".join(ids[start:start + 50]),
            "props": "labels|claims", "languages": "tr|en",
        })["entities"])

    return found


def clean_name(name):
    for suffix in (" Tren İstasyonu",):
        name = name.removesuffix(suffix)

    # "Kozyatağı (M8)" -> "Kozyatağı"
    if name.endswith(")") and " (" in name:
        name = name[:name.rindex(" (")]

    return name.strip()


def inside(lat, lng):
    return (
        BOUNDS["lat"][0] <= lat <= BOUNDS["lat"][1]
        and BOUNDS["lng"][0] <= lng <= BOUNDS["lng"][1]
    )


def collect():
    lines_of = {}

    for line, qid in METRO_LINES.items():
        result = api({
            "action": "query", "list": "search",
            "srsearch": f"haswbstatement:P81={qid}", "srlimit": 200,
        })
        for hit in result["query"]["search"]:
            lines_of.setdefault(hit["title"], set()).add(line)

    for name in MARMARAY_STATIONS:
        result = api({
            "action": "wbsearchentities", "search": f"{name} Tren İstasyonu",
            "language": "tr", "type": "item", "limit": 1,
        })
        for hit in result.get("search", []):
            lines_of.setdefault(hit["id"], set()).add("Marmaray")

    stations = []

    for qid, entity in entities(lines_of).items():
        position = coordinates(entity)
        lines = lines_of[qid]

        if position is None or not inside(*position):
            continue

        if IN_USE not in claim_ids(entity, "P5817"):
            continue

        if lines == {"Marmaray"} and (
            RAILWAY_STATION not in claim_ids(entity, "P31")
        ):
            continue

        stations.append({
            "name": clean_name(label(entity) or qid),
            "lines": lines,
            "lat": round(position[0], 6),
            "lng": round(position[1], 6),
            "wikidata": qid,
        })

    return stations


def merge(stations):
    # Imported here: the module lives in src/.
    sys.path.insert(0, str(PROJECT_ROOT / "src"))
    from analysis.transit import distance_meters

    merged = []

    for station in sorted(stations, key=lambda s: (s["name"], s["wikidata"])):
        for other in merged:
            if other["name"] == station["name"] and distance_meters(
                other["lat"], other["lng"], station["lat"], station["lng"]
            ) <= MERGE_METERS:
                other["lines"] |= station["lines"]
                break
        else:
            merged.append(dict(station, lines=set(station["lines"])))

    return [
        {
            "name": station["name"],
            "line": ", ".join(sorted(station["lines"])),
            "lat": station["lat"],
            "lng": station["lng"],
            "wikidata": station["wikidata"],
        }
        for station in sorted(merged, key=lambda s: (s["lng"], s["lat"]))
    ]


def main():
    stations = merge(collect())

    OUTPUT.write_text(json.dumps({
        "source": "Wikidata (CC0), via scripts/update_stations.py",
        "updated": time.strftime("%Y-%m-%d"),
        "stations": stations,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"{len(stations)} stations written to {OUTPUT}")


if __name__ == "__main__":
    main()
