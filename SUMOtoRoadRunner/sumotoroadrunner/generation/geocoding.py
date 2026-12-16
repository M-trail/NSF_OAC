"""
File: generation/geocoding.py

Purpose:
- Nominatim: searching a place name, and keeping the candidates that are
  places rather than things in one.
"""

from __future__ import annotations

import threading
import time
from functools import lru_cache
from typing import Optional, Tuple
import requests
from shapely.geometry import MultiPolygon, Polygon, shape


NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "SUMOtoRoadRunner/1.0 (SUMO network builder; local use)"


GOOD_CLASSES = {"boundary", "place", "aeroway", "railway", "highway", "amenity"}
GOOD_TYPES = {
    "administrative", "city", "town", "village", "municipality", "county",
    "state", "province", "borough", "suburb", "quarter", "district",
    "aerodrome", "station", "airport",
}
BAD_TYPES = {
    "parking", "school", "motorway", "residential", "apartments", "building",
    "house", "service", "yes", "bus_stop", "hamlet", "neighbourhood",
    "retail", "industrial",
}
BAD_CLASSES = {"building", "shop", "tourism", "leisure", "office"}


# =========================
# NOMINATIM / PLACE HELPERS
# =========================

# Nominatim's usage policy is one request a second at most. One turn used to ask
# once or twice; deciding whether a comma names a second place, and finding a
# reference point the first query missed, can ask three or four times in a row,
# so live requests are spaced here. Cached answers never wait.
NOMINATIM_MIN_INTERVAL_S = 1.0
_nominatim_gate = threading.Lock()
_nominatim_last = [0.0]


@lru_cache(maxsize=256)
def _nominatim_search_cached(place_name: str, limit: int = 10, dedupe: bool = True) -> tuple[dict, ...]:
    params = {
        "q": place_name,
        "format": "jsonv2",
        "limit": limit,
        "polygon_geojson": 1,
        # The structured address, so a region can be matched on what it IS and
        # not only on how its name happens to be spelled. It carries the state,
        # the country, and the ISO 3166-2 code - "US-MD" for Maryland - which is
        # the only place the abbreviation a person actually types appears at all.
        # common.location_match_words() reads it.
        "addressdetails": 1,
    }
    if not dedupe:
        # Every way of a street rather than one per name and neighbourhood.
        # Finding where two streets meet needs the segment that crosses the
        # other one, and deduplication keeps whichever segment it likes.
        params["dedupe"] = 0
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "en",
    }
    with _nominatim_gate:
        wait = NOMINATIM_MIN_INTERVAL_S - (time.monotonic() - _nominatim_last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(NOMINATIM_SEARCH, params=params, headers=headers, timeout=30)
        finally:
            _nominatim_last[0] = time.monotonic()
    r.raise_for_status()
    return tuple(r.json())


def nominatim_search(place_name: str, limit: int = 10, dedupe: bool = True) -> list[dict]:
    return list(_nominatim_search_cached(place_name.strip(), limit, dedupe))


def location_to_geometry(location: dict) -> Polygon | MultiPolygon | None:
    geojson = location.get("geojson")
    if not geojson:
        return None
    geom = shape(geojson)
    if not isinstance(geom, (Polygon, MultiPolygon)):
        return None
    return geom


def location_to_bbox(location: dict) -> Optional[Tuple[str, Tuple[float, float, float, float]]]:
    display_name = location.get("display_name", "")
    geom = location_to_geometry(location)
    if geom is None:
        return None
    west, south, east, north = geom.bounds
    return display_name, (west, south, east, north)


def location_to_point(location: dict) -> tuple[str, tuple[float, float]] | None:
    display_name = (location.get("display_name") or "").strip()
    try:
        lat = float(location.get("lat"))
        lon = float(location.get("lon"))
    except Exception:
        return None
    return display_name, (lat, lon)


def is_good_place_option(location: dict) -> bool:
    if location_to_bbox(location) is None:
        return False
    place_class = (location.get("class") or "").strip().lower()
    place_type = (location.get("type") or "").strip().lower()
    if place_class in BAD_CLASSES:
        return False
    if place_type in BAD_TYPES:
        return False
    if place_class in GOOD_CLASSES:
        return True
    if place_type in GOOD_TYPES:
        return True
    return False


def deduplicate_location_options(cands: list[dict]) -> list[dict]:
    unique: list[dict] = []
    seen = set()
    for c in cands:
        name = (c.get("display_name") or "").strip()
        bbox = tuple(round(float(x), 3) for x in c.get("boundingbox", []))
        key = (name.lower(), bbox)
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    return unique


# A census-designated place: a US community with no city limits, drawn by the
# census instead. Silver Spring, Bethesda and Columbia are among them, and the
# census outline is the only boundary OSM has for them - so "Silver Spring,
# Montgomery County" found nothing to build, and was told it was only a point.
#
# Not simply a good type, because incorporated places carry one as well:
# "Arlington, Virginia" returns the county and the census place over the same
# ground, and taking both turned an answer into a question. They are the answer
# only when nothing administrative is.
#
# (is_good_place_option's class test never fires on these: the jsonv2 format
# names that field "category", so class is always empty and only the type
# decides. Reading it now would change every candidate list at once, which is a
# bigger change than this one.)
CENSUS_PLACE_TYPES = {"census", "statistical"}


def filter_place_options(cands: list[dict], max_results: int = 5) -> list[dict]:
    usable = [c for c in cands if is_good_place_option(c)]
    if not usable:
        usable = [c for c in cands
                  if (c.get("type") or "").strip().lower() in CENSUS_PLACE_TYPES
                  and location_to_bbox(c) is not None]
    usable = deduplicate_location_options(usable)
    return usable[:max_results]


def filter_center_options(cands: list[dict], max_results: int = 5) -> list[dict]:
    usable = []
    seen = set()
    for c in cands:
        point_info = location_to_point(c)
        if point_info is None:
            continue
        name, (lat, lon) = point_info
        key = (name.lower(), round(lat, 5), round(lon, 5))
        if key in seen:
            continue
        seen.add(key)
        usable.append(c)
    return usable[:max_results]
