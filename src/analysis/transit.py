"""
Estimated walking time from a listing to the nearest rail station.

Station coordinates are stored in config/rail_stations.json (metro and
Marmaray stations, built once by scripts/update_stations.py), so no
request is made while listings are processed.

The walking time is an estimate: the straight-line distance times
DETOUR_FACTOR (streets are not straight), at WALKING_METERS_PER_MINUTE.
Listing coordinates are set by the seller and may be approximate.
"""

import json
import math
from functools import lru_cache
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIONS_FILE = PROJECT_ROOT / "config" / "rail_stations.json"

EARTH_RADIUS_METERS = 6_371_000
DETOUR_FACTOR = 1.3
WALKING_METERS_PER_MINUTE = 80      # about 4.8 km/h

# Coordinates outside this box are not Istanbul: ignored as wrong data.
ISTANBUL_BOUNDS = {"lat": (40.75, 41.60), "lng": (27.95, 29.95)}


def distance_meters(lat1, lng1, lat2, lng2):
    """Great-circle (straight-line) distance in meters."""

    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )

    return 2 * EARTH_RADIUS_METERS * math.asin(math.sqrt(a))


def walking_minutes(meters):
    """Estimated walking minutes for a straight-line distance."""

    return max(1, math.ceil(meters * DETOUR_FACTOR / WALKING_METERS_PER_MINUTE))


def valid_coordinates(lat, lng):
    """True for numeric coordinates inside Istanbul."""

    for value in (lat, lng):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if math.isnan(value):
            return False

    low, high = ISTANBUL_BOUNDS["lat"]
    west, east = ISTANBUL_BOUNDS["lng"]

    return low <= lat <= high and west <= lng <= east


@lru_cache(maxsize=1)
def load_stations(path=STATIONS_FILE):
    """Stations from the stations file; empty if the file is missing."""

    path = Path(path)

    if not path.exists():
        return ()

    data = json.loads(path.read_text(encoding="utf-8"))

    return tuple(data["stations"])


def nearest_station(lat, lng, stations=None):
    """
    The nearest station with distance and estimated walking minutes:
    {"name", "line", "meters", "minutes"}, or None without valid
    coordinates or station data.
    """

    if not valid_coordinates(lat, lng):
        return None

    if stations is None:
        stations = load_stations()

    best = None

    for station in stations:
        meters = distance_meters(lat, lng, station["lat"], station["lng"])

        if best is None or meters < best[0]:
            best = (meters, station)

    if best is None:
        return None

    meters, station = best

    return {
        "name": station["name"],
        "line": station.get("line") or "",
        "meters": round(meters),
        "minutes": walking_minutes(meters),
    }


def station_label(station):
    """'Kartal (M4)' or 'Kartal'."""

    if station["line"]:
        return f"{station['name']} ({station['line']})"

    return station["name"]
