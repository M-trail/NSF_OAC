"""
File: generation/area.py

Purpose:
- The area to build: a bounding box or radius typed as text, the polygon
  for a place or several, and the size guard.
"""

from __future__ import annotations

import math
import os
import re
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from .geocoding import location_to_geometry


# =========================
# FLEXIBLE BBOX HELPERS
# =========================

def normalize_bbox(west: float, south: float, east: float, north: float) -> tuple[float, float, float, float]:
    return (
        min(west, east),
        min(south, north),
        max(west, east),
        max(south, north),
    )


def parse_flexible_bbox(text: str | None) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    normalized = text.lower()
    patterns = {
        "north": r"(?:north|n|top|upper)\s*[:=]?\s*([-+]?\d+(?:\.\d+)?)",
        "south": r"(?:south|s|bottom|lower)\s*[:=]?\s*([-+]?\d+(?:\.\d+)?)",
        "east": r"(?:east|e|right)\s*[:=]?\s*([-+]?\d+(?:\.\d+)?)",
        "west": r"(?:west|w|left)\s*[:=]?\s*([-+]?\d+(?:\.\d+)?)",
    }
    values: dict[str, float] = {}
    for key, pattern in patterns.items():
        m = re.search(pattern, normalized)
        if m:
            values[key] = float(m.group(1))
    if not all(k in values for k in ("west", "south", "east", "north")):
        return None
    west, south, east, north = normalize_bbox(
        values["west"], values["south"], values["east"], values["north"]
    )
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
        return None
    return (west, south, east, north)


def parse_bbox_values(values: list[float] | tuple[float, float, float, float] | None) -> tuple[float, float, float, float] | None:
    if not values or len(values) != 4:
        return None
    try:
        west, south, east, north = [float(v) for v in values]
    except Exception:
        return None
    west, south, east, north = normalize_bbox(west, south, east, north)
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
        return None
    return (west, south, east, north)


def parse_bbox_any(text: str | None) -> tuple[float, float, float, float] | None:
    directional = parse_flexible_bbox(text)
    if directional is not None:
        return directional
    if not text:
        return None
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", text)
    if len(nums) != 4:
        return None
    return parse_bbox_values([float(n) for n in nums])


def parse_bbox_text(text: str | None) -> tuple[float, float, float, float] | None:
    return parse_bbox_any(text)


def parse_lat_lon_text(text: str | None) -> tuple[float, float] | None:
    """A centre written as a latitude and a longitude, and nothing else.

    It used to take any two numbers in the text, which is fine while a centre
    is a bare name and wrong the moment it has numbers in it: "5th Avenue & 42nd
    Street, New York" read as 5 N 42 E, in Somalia.
    """
    if not text or not re.fullmatch(r"\s*\(?\s*[-+]?\d+(?:\.\d+)?\s*[,\s]\s*[-+]?\d+(?:\.\d+)?\s*\)?\s*", text):
        return None
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", text)
    if len(nums) != 2:
        return None
    try:
        lat = float(nums[0]); lon = float(nums[1])
    except Exception:
        return None
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        return (lat, lon)
    return None


def parse_radius_to_meters(text: str | None) -> float | None:
    if not text:
        return None
    normalized = text.strip().lower()
    normalized = normalized.replace("kilometres", "km").replace("kilometers", "km")
    normalized = normalized.replace("kilometre", "km").replace("kilometer", "km")
    normalized = normalized.replace("miles", "mile").replace("meters", "meter")
    normalized = normalized.replace("metres", "meter").replace("metre", "meter")
    # Feet and yards. Unrecognised, "1000 feet" was a thousand kilometres.
    normalized = normalized.replace("feet", "ft").replace("foot", "ft")
    normalized = normalized.replace("yards", "yd").replace("yard", "yd").replace("yds", "yd")
    # The units as Korean writes them, and as the translator hands them back.
    # With no unit recognised a number is kilometres, so "500 미터" was 500 km
    # and "1 마일" was 1 km. "킬로미터" goes before "킬로" and "미터", which are
    # both inside it.
    for spoken, unit in (("킬로미터", "km"), ("킬로", "km"), ("키로", "km"), ("미터", "meter"),
                         ("마일", "mile"), ("kilos", "km"), ("kilo", "km"), ("kms", "km")):
        normalized = normalized.replace(spoken, unit)
    # A thousands separator ends the number otherwise, so "1,500 meters" was
    # read as "1" with no unit and came back as one kilometre - a request for
    # 1.5 km answered with 1 km, and nothing said so. Only a comma sitting
    # between digits in groups of three is one; "1,5" stays two numbers.
    normalized = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", normalized)
    # A hyphen between the number and the unit ends the number the same way:
    # "10-mile" was read as 10 with no unit, which is 10 km, not 16.1, and
    # "1.5-mile" as 1.5 km. The dashes are the ones distance._NUMBER_UNIT_GAP allows.
    m = re.search(r"([-+]?\d+(?:\.\d+)?)(?:\s*[-\u2010-\u2013]\s*(?=[a-z])|\s*)(km|mile|mi|meter|m|ft|yd)?",
                  normalized)
    if not m:
        return None
    value = float(m.group(1))
    unit = (m.group(2) or "km").strip()
    # A zero or negative radius is read rather than refused here, so that the
    # caller can say "a radius has to be greater than zero" and name the number
    # back. Refusing it here reaches the same caller as "could not be read",
    # which is a worse answer to a number that was read perfectly well.
    if unit == "km":
        return value * 1000.0
    if unit in {"mile", "mi"}:
        return value * 1609.344
    if unit in {"meter", "m"}:
        return value
    if unit == "ft":
        return value * 0.3048
    if unit == "yd":
        return value * 0.9144
    return None


# =========================
# AREA HELPERS
# =========================

def bbox_to_polygon(bbox: tuple[float, float, float, float]) -> Polygon:
    west, south, east, north = bbox
    return box(west, south, east, north)


def point_radius_to_bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    lat_delta = radius_m / 111_320.0
    lon_scale = max(math.cos(math.radians(lat)), 1e-6)
    lon_delta = radius_m / (111_320.0 * lon_scale)
    return (lon - lon_delta, lat - lat_delta, lon + lon_delta, lat + lat_delta)


# =========================
# AREA SIZE GUARD
# =========================

# An area the size of a country, and an area of no size at all, are both
# mistakes the user should hear about before the download rather than after it.
# Between them the download, netconvert and overlay have no natural ceiling:
# nothing else in the pipeline says no, and the browser UI just sits there.
#
# The ceiling is set from measured Nominatim bboxes rather than from published
# city areas, because a city's bbox is always larger than the city:
#
#   College Park 30    Manhattan 265    Washington DC 412    Seoul 1,117
#   Chicago 1,444      San Francisco 2,512   Greater London 2,622
#   Los Angeles 3,547  Busan 4,898  |  Maryland 79,310   Texas 1,475,523
#
# Every metro area lands under 5,000 and the smallest state is 79,310, so
# 10,000 sits in open space between "a city" and "a mistake". It is not a
# promise that 10,000 km2 converts quickly - it is the line past which the
# request was almost certainly not meant. "Tokyo" is the case that pays for
# this: Tokyo Metropolis legally includes the Ogasawara Islands a thousand
# kilometres out to sea, so its bbox measures 3,126,552 km2.
#
# Both bounds are overridable, because a deliberately huge request is somebody
# else's research question, not an error.
DEFAULT_MAX_AREA_KM2 = 10_000.0
DEFAULT_MIN_AREA_KM2 = 0.01


def get_env_float(name: str, default: float) -> float:
    """Read a positive float environment variable, falling back when unusable."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def bbox_area_km2(bbox: tuple[float, float, float, float]) -> float:
    """Approximate the ground area of a lon/lat bbox in square kilometres.

    A rectangular approximation at the bbox's mean latitude. It only has to be
    good enough to tell a city from a continent.
    """
    west, south, east, north = [float(value) for value in bbox]
    mean_lat = math.radians((north + south) / 2.0)
    lat_km = (north - south) * 110.574
    lon_km = (east - west) * 111.320 * math.cos(mean_lat)
    return abs(lat_km * lon_km)


def area_spec_bbox(area_spec: dict) -> tuple[float, float, float, float] | None:
    """Return the bbox an area spec covers, whatever mode produced it."""
    bbox = (area_spec or {}).get("bbox")
    if bbox is None:
        polygon = (area_spec or {}).get("polygon")
        bbox = getattr(polygon, "bounds", None)
    if bbox is None:
        return None
    try:
        west, south, east, north = [float(value) for value in bbox]
    except (TypeError, ValueError):
        return None
    return (west, south, east, north)


def describe_area_size_problem(area_spec: dict) -> list[str] | None:
    """Report an area too large or too small to be worth downloading.

    Returns user-facing lines, or None when the area is usable. The check is on
    the bbox every area mode ends up with, so a place polygon the size of a
    country is caught the same way a hand-typed bbox is.
    """
    bbox = area_spec_bbox(area_spec)
    if bbox is None:
        return None

    area_km2 = bbox_area_km2(bbox)
    max_km2 = get_env_float("SUMOTOROADRUNNER_MAX_AREA_KM2", DEFAULT_MAX_AREA_KM2)
    min_km2 = get_env_float("SUMOTOROADRUNNER_MIN_AREA_KM2", DEFAULT_MIN_AREA_KM2)

    if area_km2 > max_km2:
        west, south, east, north = bbox
        return [
            f"That area is about {area_km2:,.0f} km2, over the {max_km2:,.0f} km2 limit.",
            f"Requested bbox : {west:.4f} {south:.4f} {east:.4f} {north:.4f}",
            "Downloading and converting an area this size can take hours and fill the disk.",
            "Ask for a smaller area, or raise the limit with SUMOTOROADRUNNER_MAX_AREA_KM2.",
        ]

    if area_km2 < min_km2:
        west, south, east, north = bbox
        return [
            f"That area is about {area_km2:.6f} km2, under the {min_km2} km2 minimum.",
            f"Requested bbox : {west:.4f} {south:.4f} {east:.4f} {north:.4f}",
            "West and east, or south and north, are probably the same value.",
            "Widen the area, or lower the minimum with SUMOTOROADRUNNER_MIN_AREA_KM2.",
        ]

    return None


def make_place_area_spec(location: dict) -> dict:
    geom = location_to_geometry(location)
    if geom is None:
        raise ValueError("Selected location has no usable polygon.")
    return {
        "area_mode": "place",
        "label": location.get("display_name", "place"),
        "polygon": geom,
        "bbox": geom.bounds,
        "source": "place boundary",
    }


def make_multi_place_area_spec(locations: list[dict], label: str | None = None) -> dict:
    geoms = [location_to_geometry(c) for c in locations]
    geoms = [g for g in geoms if g is not None]
    if not geoms:
        raise ValueError("No usable place polygons were found for the selected places.")
    merged = unary_union(geoms)
    names = [c.get("display_name", "") for c in locations]
    return {
        "area_mode": "multi_place",
        "label": label or " + ".join(names),
        "polygon": merged,
        "bbox": merged.bounds,
        "source": "merged place boundaries",
    }


def make_bbox_area_spec(bbox: tuple[float, float, float, float], label: str | None = None) -> dict:
    return {
        "area_mode": "bbox",
        "label": label or f"bbox_{bbox}",
        "polygon": bbox_to_polygon(bbox),
        "bbox": bbox,
        "source": "custom bbox",
    }


def make_point_radius_area_spec(center_label: str, lat: float, lon: float, radius_m: float) -> dict:
    bbox = point_radius_to_bbox(lat, lon, radius_m)
    return {
        "area_mode": "point_radius",
        "label": f"{center_label}_{int(round(radius_m))}m",
        "bbox": bbox,
        "polygon": bbox_to_polygon(bbox),
        "center": (lat, lon),
        "radius_m": radius_m,
        "source": f"point-radius around {center_label}",
    }
