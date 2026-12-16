"""
File: flow/center_point.py

Purpose:
- The reference point of a radius request: a landmark, a place, or the
  junction of two streets.
"""

from __future__ import annotations

import math
import re

from ..shared import ui
from ..generation.geocoding import filter_center_options, nominatim_search
from .output import progress_spinner
from .places import apply_location_filter, name_and_hint, place_lies_in


# =========================
# A REFERENCE POINT
# =========================

# Two carriageways of one street meet a cross street at nodes a few metres
# apart, and a junction drawn as two ways that do not share a node is still a
# junction. Past this they are two streets that pass near each other.
JUNCTION_TOLERANCE_M = 40.0


def _metres_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dy = (lat1 - lat2) * 110_574.0
    dx = (lon1 - lon2) * 111_320.0 * math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.hypot(dx, dy)


def junction_candidates(first: str, second: str, qualifier: str = "") -> list[dict]:
    """Where two named streets meet, as center candidates.

    Nominatim has no search for a junction: "Baltimore Avenue and Knox Road,
    College Park" is not a name, and what it does find for it is one of the two
    streets, somewhere along its length. Both streets are there, though, each as
    the line of its ways, and where two lines meet is arithmetic. One candidate
    per place they meet; a long street can cross another more than once.
    """
    from shapely.geometry import shape as geometry_shape
    from shapely.ops import nearest_points

    def ways(street: str) -> list[dict]:
        asked = f"{street}, {qualifier}" if qualifier else street
        return [r for r in nominatim_search(asked, limit=40, dedupe=False)
                if (r.get("geojson") or {}).get("type") in {"LineString", "MultiLineString"}]

    pairs: list[tuple[float, float, float, dict]] = []
    second_ways = ways(second)
    for a in ways(first):
        line_a = geometry_shape(a["geojson"])
        for b in second_ways:
            point_a, point_b = nearest_points(line_a, geometry_shape(b["geojson"]))
            pairs.append((_metres_between(point_a.y, point_a.x, point_b.y, point_b.x),
                          (point_a.y + point_b.y) / 2.0, (point_a.x + point_b.x) / 2.0, a))
    pairs.sort(key=lambda pair: pair[0])

    meeting = [pair for pair in pairs if pair[0] <= JUNCTION_TOLERANCE_M]
    if not meeting and pairs and pairs[0][0] <= JUNCTION_NEAR_MISS_M:
        # Nominatim does not always return the segment that crosses the other
        # street, even with deduplication off: measured on Baltimore Avenue and
        # Knox Road in College Park, the nearest segments it returned stopped 64 m
        # either side of the junction. The gap between them is the junction.
        meeting = pairs[:1]

    meetings: list[dict] = []
    for _, lat, lon, a in meeting:
        if any(_metres_between(lat, lon, float(m["lat"]), float(m["lon"])) < 150.0 for m in meetings):
            continue
        where = (a.get("display_name") or "").split(", ", 1)
        meetings.append({
            "display_name": f"{first} & {second}" + (f", {where[1]}" if len(where) > 1 else ""),
            "lat": f"{lat:.7f}", "lon": f"{lon:.7f}",
            "class": "highway", "type": "junction",
            "address": a.get("address") or {},
        })
    return meetings[:5]


# Past this the two streets pass near each other rather than meet, even allowing
# for a missing segment between them.
JUNCTION_NEAR_MISS_M = 150.0

_JUNCTION_JOIN = re.compile(r"\s+(?:&|and|at|/)\s+|\s*&\s*|\s*/\s*", re.I)


def literal_center_candidates(query: str) -> tuple[list[dict], str]:
    """Candidates for a reference point from its own words, and what found them.

    The name as typed is often not how Nominatim has it, so several searches are
    tried in order, stopping at the first that finds anything:

      1. A junction written with "&": the two streets, met.
      2. The name as written. When it carries a qualifier ("Union Station,
         Washington DC") the candidates are narrowed by it, because Nominatim
         puts Toronto's Union Station first either way.
      3. Without the lower-case words it ends in: "College Park Metro station"
         finds nothing and "College Park Metro" finds the station.
      4. The name without its qualifier, keeping only candidates that lie in the
         qualifier. Never the unfiltered list: Union Station in Toronto is not a
         better answer than none.
      5. Two streets joined by "and" or "at" with no marker, as a junction.
    """
    query = (query or "").strip()
    head, qualifier = name_and_hint(query)
    parts = _JUNCTION_JOIN.split(head, maxsplit=1)
    streets = (parts[0].strip(), parts[1].strip()) if len(parts) == 2 and all(p.strip() for p in parts) else None

    def with_qualifier(name: str) -> str:
        return f"{name}, {qualifier}" if qualifier else name

    if streets and "&" in head:
        found = junction_candidates(streets[0], streets[1], qualifier)
        if found:
            return found, with_qualifier(f"{streets[0]} & {streets[1]}")

    found = filter_center_options(nominatim_search(query, limit=10), max_results=10)
    if found:
        if qualifier:
            found = apply_location_filter(qualifier, found) or found
        return found[:5], query

    trimmed = re.sub(r"(?:\s+[a-z][\w'-]*)+$", "", head).strip()
    if trimmed and trimmed != head and re.search(r"[A-Z]", trimmed):
        found = filter_center_options(nominatim_search(with_qualifier(trimmed), limit=10), max_results=10)
        if found:
            if qualifier:
                found = apply_location_filter(qualifier, found) or found
            return found[:5], with_qualifier(trimmed)

    if qualifier:
        found = [c for c in filter_center_options(nominatim_search(head, limit=10), max_results=10)
                 if place_lies_in(c, qualifier)]
        if found:
            return found[:5], head

    if streets and "&" not in head:
        found = junction_candidates(streets[0], streets[1], qualifier)
        if found:
            return found, with_qualifier(f"{streets[0]} & {streets[1]}")
    return [], ""


def resolve_center_locations(query: str) -> list[dict]:
    """Candidates for the centre of a point-and-radius area (literal_center_candidates)."""
    with progress_spinner(f'  - Searching center candidates for "{query}"'):
        found, searched = literal_center_candidates(query)
    if found and searched and searched != query:
        ui.notice(f'Found the reference point by searching "{searched}".')
    return found


def describe_unfound_center(query: str) -> list[str]:
    lines = [f'No reference point named "{query}" was found on OpenStreetMap (Nominatim).']
    head, qualifier = name_and_hint(query)
    if not qualifier:
        lines.append(f"Adding the city or state often helps: 2 km around {head}, <city or state>")
    if _JUNCTION_JOIN.search(head):
        lines.append("A junction is found from its two street names: 1 km around Baltimore Avenue & Knox Road, College Park")
    lines.append("Coordinates always work: 2 km around 38.9807, -76.9369")
    return lines
