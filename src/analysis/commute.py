"""
Estimated door-to-door public transport time from a listing to a place
the user goes to often (destinations in the search profile).

No request is made: the rail network (M4, M5, M8 and Marmaray on the
Asian side) is built from config/rail_stations.json and the station
order below. A trip is

    first leg (walk, or bus when that is faster) to a boarding station
    + wait for that line
    + ride, with transfers (transfer walk + wait for the next line)
    + last leg (walk or bus) from the alighting station,

or the first-leg estimate straight to the destination when that is
shorter. Bus legs use an average road speed and wait; there is no bus
timetable, so all numbers are estimates (typically within ~10 min).
"""

import heapq
import math
from functools import lru_cache

from analysis.transit import (
    DETOUR_FACTOR,
    WALKING_METERS_PER_MINUTE,
    distance_meters,
    load_stations,
    valid_coordinates,
)


# Station order along each line, as named in config/rail_stations.json.
LINES = {
    "M4": [
        "Kadıköy", "Ayrılık Çeşmesi", "Acıbadem", "Ünalan", "Göztepe",
        "Yenisahra", "Kozyatağı", "Bostancı", "Küçükyalı", "Maltepe",
        "Huzurevi", "Gülsuyu", "Esenkent", "Hastane-Adliye", "Soğanlık",
        "Kartal", "Yakacık-Adnan Kahveci", "Pendik", "Tavşantepe",
        "Fevzi Çakmak-Hastane", "Yayalar-Şeyhli", "Kurtköy",
        "Sabiha Gökçen Havalimanı",
    ],
    "M5": [
        "Üsküdar", "Fıstıkağacı", "Bağlarbaşı", "Altunizade", "Kısıklı",
        "Bulgurlu", "Ümraniye", "Çarşı", "Yamanevler", "Çakmak",
        "Ihlamurkuyu", "Altınşehir", "İmam Hatip Lisesi", "Dudullu",
        "Necip Fazıl", "Çekmeköy", "Meclis", "Sarıgazi",
        "Sancaktepe Şehir Hastanesi", "Sancaktepe", "Samandıra Merkez",
        "Veysel Karani", "Hasanpaşa", "Sultanbeyli",
    ],
    "M8": [
        "Bostancı", "Emin Ali Paşa", "Ayşekadın", "Kozyatağı",
        "Küçükbakkalköy", "İçerenköy", "Kayışdağı", "Mevlana", "İMES",
        "MODOKO-KEYAP", "Dudullu", "Huzur", "Parseller",
    ],
    "Marmaray": [
        "Üsküdar", "Ayrılık Çeşmesi", "Söğütlüçeşme", "Feneryolu",
        "Göztepe", "Erenköy", "Suadiye", "Bostancı", "Küçükyalı",
        "İdealtepe", "Süreyya Plajı", "Maltepe", "Cevizli", "Atalar",
        "Başak", "Kartal", "Yunus", "Pendik", "Kaynarca", "Tersane",
        "Güzelyalı", "Aydıntepe", "İçmeler", "Tuzla",
    ],
}

# Minutes between two stops, and average wait (half the headway).
RIDE_MINUTES = {"M4": 2.2, "M5": 2.0, "M8": 2.0, "Marmaray": 2.5}
WAIT_MINUTES = {"M4": 4, "M5": 4, "M8": 4, "Marmaray": 5}

# Interchanges inside one station (walking minutes between platforms).
TRANSFERS = {
    ("Üsküdar", "M5", "Marmaray"): 4,
    ("Ayrılık Çeşmesi", "M4", "Marmaray"): 4,
    ("Kozyatağı", "M4", "M8"): 4,
    ("Bostancı", "M8", "Marmaray"): 5,
    ("Dudullu", "M5", "M8"): 4,
}

# Other stations of the same name on two lines are separate stations
# (M4 runs along the D-100, Marmaray along the coast): changing there
# means walking between them, allowed up to this distance.
WALKING_TRANSFER_METERS = 1600

# Bus legs: wait, road distance factor and average speed (with stops).
BUS_WAIT_MINUTES = 8
BUS_ROAD_FACTOR = 1.4
BUS_METERS_PER_MINUTE = 300         # about 18 km/h

# Stations considered for the first and last leg, and the longest
# trip made without rail (a direct bus line is assumed only that close).
ACCESS_METERS = 3500
DIRECT_METERS = 4000


def walk_minutes(meters):
    return meters * DETOUR_FACTOR / WALKING_METERS_PER_MINUTE


def bus_minutes(meters):
    return BUS_WAIT_MINUTES + meters * BUS_ROAD_FACTOR / BUS_METERS_PER_MINUTE


def leg(meters):
    """(minutes, "yürüme" | "otobüs") for a leg without rail."""

    walking = walk_minutes(meters)
    bus = bus_minutes(meters)

    return (walking, "yürüme") if walking <= bus else (bus, "otobüs")


@lru_cache(maxsize=1)
def network():
    """
    {(line, name): (lat, lng)} for every station on LINES that the
    stations file has, and the edges {node: [(node, minutes), ...]}.
    """

    coordinates = {}

    for station in load_stations():
        for line in (station.get("line") or "").split(","):
            coordinates[(line.strip(), station["name"])] = (
                station["lat"], station["lng"]
            )

    nodes = {}
    edges = {}

    def connect(a, b, minutes):
        edges.setdefault(a, []).append((b, minutes))
        edges.setdefault(b, []).append((a, minutes))

    for line, names in LINES.items():
        previous = None

        for name in names:
            node = (line, name)

            if node not in coordinates:
                # Missing from the stations file: the line continues
                # past it (one stop longer).
                continue

            nodes[node] = coordinates[node]

            if previous is not None:
                stops = names.index(name) - names.index(previous[1])
                connect(previous, node, stops * RIDE_MINUTES[line])

            previous = node

    def transfer(a, b, minutes):
        # Changing to a line means waiting for it. times_to() searches
        # backwards from the destination: the edge a -> b there is a
        # traveller at b changing to a's line, so it waits for a's line.
        edges.setdefault(a, []).append((b, minutes + WAIT_MINUTES[a[0]]))
        edges.setdefault(b, []).append((a, minutes + WAIT_MINUTES[b[0]]))

    joined = set()

    for (name, line_a, line_b), minutes in TRANSFERS.items():
        a, b = (line_a, name), (line_b, name)

        if a in nodes and b in nodes:
            transfer(a, b, minutes)
            joined.add(frozenset((a, b)))

    by_name = {}
    for node in nodes:
        by_name.setdefault(node[1], []).append(node)

    for same in by_name.values():
        for i, a in enumerate(same):
            for b in same[i + 1:]:
                if frozenset((a, b)) in joined:
                    continue

                meters = distance_meters(*nodes[a], *nodes[b])

                if meters <= WALKING_TRANSFER_METERS:
                    transfer(a, b, walk_minutes(meters))

    return nodes, edges


@lru_cache(maxsize=16)
def times_to(lat, lng):
    """
    {node: (minutes from boarding a train at node to the destination,
    alighting node, last leg mode)}, without the first wait.
    """

    nodes, edges = network()
    best = {}
    queue = []

    for node, (s_lat, s_lng) in nodes.items():
        meters = distance_meters(s_lat, s_lng, lat, lng)

        if meters <= ACCESS_METERS:
            minutes, mode = leg(meters)
            best[node] = (minutes, node, mode)
            heapq.heappush(queue, (minutes, node))

    while queue:
        minutes, node = heapq.heappop(queue)

        if minutes > best[node][0]:
            continue

        for neighbour, cost in edges.get(node, ()):
            total = minutes + cost

            if neighbour not in best or total < best[neighbour][0]:
                best[neighbour] = (total, best[node][1], best[node][2])
                heapq.heappush(queue, (total, neighbour))

    return best


def label(node):
    line, name = node
    return f"{name} ({line})"


def commute(lat, lng, destination):
    """
    Estimated trip from a listing to a destination
    ({"lat", "lng", ...}):

        {"minutes": int, "route": "Kartal (M4) → Küçükyalı (M4), otobüs"}

    or None without valid coordinates.
    """

    if not valid_coordinates(lat, lng):
        return None

    d_lat, d_lng = destination["lat"], destination["lng"]
    nodes, _ = network()
    to_destination = times_to(d_lat, d_lng)

    options = []

    direct = distance_meters(lat, lng, d_lat, d_lng)

    if direct <= DIRECT_METERS:
        minutes, mode = leg(direct)
        options.append((minutes, f"doğrudan {mode}"))

    for node, (s_lat, s_lng) in nodes.items():
        if node not in to_destination:
            continue

        meters = distance_meters(lat, lng, s_lat, s_lng)

        if meters > ACCESS_METERS:
            continue

        first, first_mode = leg(meters)
        rest, alight, last_mode = to_destination[node]
        minutes = first + WAIT_MINUTES[node[0]] + rest

        parts = [label(node)]
        if alight != node:
            parts.append(label(alight))

        route = " → ".join(parts)
        extras = [
            f"istasyona {first_mode}" if first_mode == "otobüs" else None,
            f"son kısım {last_mode}",
        ]
        route += ", " + ", ".join(extra for extra in extras if extra)

        options.append((minutes, route))

    if not options:
        return None

    minutes, route = min(options, key=lambda option: option[0])

    return {"minutes": max(1, math.ceil(minutes)), "route": route}


def commutes(listing, destinations):
    """{destination key: commute(...) or None} for a listing dict."""

    lat, lng = listing.get("latitude"), listing.get("longitude")

    return {
        destination["key"]: commute(lat, lng, destination)
        for destination in destinations
    }
