"""
File: flow/places.py

Purpose:
- Finding the places a request names: Nominatim candidates, narrowed by the
  state / country field, several places built as one area, and choosing one
  from a list.
"""

from __future__ import annotations

import math
import re

from ..shared import ui
from ..shared.state import Mode, SessionState
from ..generation.geocoding import (
    location_to_bbox,
    filter_center_options,
    filter_place_options,
    nominatim_search,
)
from ..generation.area import (
    make_multi_place_area_spec,
    make_place_area_spec,
    make_point_radius_area_spec,
    parse_radius_to_meters,
)
from .output import print_ui, print_question, progress_spinner
from .common import (
    common_normalize_text,
    common_name_words,
    _REGION_ADDRESS_KEYS,
    location_match_words,
    common_filter_tokens,
)
from .build import flow_begin_build


# =========================
# MULTI-PLACE GAP HELPERS
# =========================

MAX_MULTI_PLACE_BBOX_GAP_KM = 5.0


def _km_per_lon_degree_at_lat(lat_deg: float) -> float:
    return 111.320 * max(math.cos(math.radians(lat_deg)), 1e-6)


def bbox_gap_km(bbox1: tuple[float, float, float, float], bbox2: tuple[float, float, float, float]) -> float:
    west1, south1, east1, north1 = bbox1
    west2, south2, east2, north2 = bbox2

    if east1 < west2:
        dx_deg = west2 - east1
    elif east2 < west1:
        dx_deg = west1 - east2
    else:
        dx_deg = 0.0

    if north1 < south2:
        dy_deg = south2 - north1
    elif north2 < south1:
        dy_deg = south1 - north2
    else:
        dy_deg = 0.0

    mid_lat = (south1 + north1 + south2 + north2) / 4.0
    dx_km = dx_deg * _km_per_lon_degree_at_lat(mid_lat)
    dy_km = dy_deg * 110.574
    return math.hypot(dx_km, dy_km)


def location_bbox(location: dict) -> tuple[float, float, float, float] | None:
    info = location_to_bbox(location)
    if info is None:
        return None
    _, bbox = info
    return bbox


def multi_place_max_bbox_gap_km(locations: list[dict]) -> float:
    bboxes = [location_bbox(c) for c in locations]
    bboxes = [b for b in bboxes if b is not None]
    if len(bboxes) < 2:
        return 0.0

    max_gap = 0.0
    for i in range(len(bboxes)):
        for j in range(i + 1, len(bboxes)):
            gap = bbox_gap_km(bboxes[i], bboxes[j])
            if gap > max_gap:
                max_gap = gap
    return max_gap


def multi_place_bbox_gap_ok(locations: list[dict], limit_km: float = MAX_MULTI_PLACE_BBOX_GAP_KM) -> tuple[bool, float]:
    max_gap = multi_place_max_bbox_gap_km(locations)
    return max_gap <= limit_km, max_gap


# =========================
# CANDIDATE HELPERS
# =========================

def apply_location_filter(filter_text: str, locations: list[dict]) -> list[dict]:
    tokens = common_filter_tokens(filter_text, locations)
    if not tokens:
        return []

    narrowed: list[dict] = []
    for candidate in locations:
        words = location_match_words(candidate)
        if words and all(token in words for token in tokens):
            narrowed.append(candidate)
    return narrowed


def auto_filter_locations_from_request(request: dict, locations: list[dict]) -> list[dict]:
    """Use request.region_hint before asking for a location choice.

    The form has a separate state / country field, and what is typed there
    narrows the candidate list before the user is asked to choose.
    """
    hint = (request.get("region_hint") or "").strip()
    if not hint:
        return locations

    narrowed = apply_location_filter(hint, locations)
    return narrowed or locations


def show_location_options(locations: list[dict], label: str = "Multiple places found. Choose one:") -> None:
    lines = [label, ""]
    for i, c in enumerate(locations, 1):
        name = c.get("display_name", "")
        place_type = c.get("type", "")
        place_class = c.get("class", "")
        label_suffix = f" ({place_type})" if place_type else (f" ({place_class})" if place_class else "")
        lines.append(f"  {i}) {name}{label_suffix}")
    lines.extend(["", "Choose one."])
    print_question("Location selection", lines)


def begin_location_selection(
    state: SessionState,
    kind: str,
    query: str,
    locations: list[dict],
    request: dict,
    prompt_label: str,
) -> None:
    state.location_options = list(locations)
    state.pending_request = dict(request)
    state.pending_location_kind = kind
    state.pending_location_query = query
    state.mode = Mode.AWAITING_LOCATION
    show_location_options(locations, prompt_label)


def place_candidates(query: str, region_hint: str = "") -> list[dict]:
    """resolve_place_locations() without the spinner, for the checks that ask quietly."""
    hint = (region_hint or "").strip()
    asked = f"{query}, {hint}" if hint else query
    found = filter_place_options(nominatim_search(asked, limit=10), max_results=5)
    if found or not hint:
        return found
    return filter_place_options(nominatim_search(query, limit=10), max_results=5)


def resolve_place_locations(query: str, region_hint: str = "") -> list[dict]:
    """Candidates for a place, asked for with the qualifier the user gave.

    The hint used to be kept back and applied to the results afterwards, which
    threw away the one component that already knows what "MD" means: Nominatim
    resolves "College Park, MD" to the single Maryland one, while "College Park"
    alone returns four places on three continents.

    Asking with the hint is not enough on its own - "Cambridge, MA" still returns
    the two English Cambridges, and they score higher - so the hint is still
    applied to what comes back. This only means the filter is usually handed a
    shorter and better list to work on.

    A hint that finds nothing is a hint that hurt: the search is repeated
    without it rather than reporting no such place.
    """
    hint = (region_hint or "").strip()
    asked = f"{query}, {hint}" if hint else query
    with progress_spinner(f'  - Searching location candidates for "{asked}"'):
        return place_candidates(query, hint)


def split_commas(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\s*,\s*", text or "") if part.strip()]


def name_and_hint(name: str) -> tuple[str, str]:
    """ "College Park, Maryland" -> ("College Park", "Maryland")."""
    head, _, rest = (name or "").partition(",")
    return head.strip(), rest.strip(" ,")


# =========================
# WHERE A PLACE LIES
# =========================

# Where a place lies, as its structured address spells it. Wider than
# _REGION_ADDRESS_KEYS, which narrows a list of candidates by region: a
# qualifier can also name the city a district is in - "Gangnam, Seoul",
# "Georgetown, Washington" - and that is still where the place is.
_CONTAINER_ADDRESS_KEYS = _REGION_ADDRESS_KEYS + (
    "city", "town", "village", "municipality", "borough", "city_district", "suburb", "district",
)

def place_lies_in(candidate: dict, where: str) -> bool:
    """Whether every word of `where` names somewhere this candidate is inside."""
    tokens = common_normalize_text(re.sub(r"\.", "", where or "")).split()
    if not tokens:
        return False
    words = location_match_words(candidate)
    address = candidate.get("address") or {}
    if isinstance(address, dict):
        for key in _CONTAINER_ADDRESS_KEYS:
            words |= common_name_words(str(address.get(key) or ""))
    return all(token in words for token in tokens)


def near_every_other_place(locations: list[dict], resolved: list[dict], pending: list[str]) -> list[dict]:
    """The candidates that can be merged with every other place in the list.

    A combined area is refused when its places are more than
    MAX_MULTI_PLACE_BBOX_GAP_KM apart, so a candidate further than that from
    every candidate of another place in the list can never be the one meant.
    Asking about it anyway was the rule: "College Park and Greenbelt" put four
    College Parks on three continents in front of the user, beside a Greenbelt
    that is next door to exactly one of them.

    Nothing is dropped when nothing would be left: the gap check at the end then
    says the places are too far apart, which is the true answer.
    """
    if len(locations) <= 1:
        return locations

    others: list[list[dict]] = [[r] for r in resolved]
    for name in pending:
        query, hint = name_and_hint(name)
        try:
            found = place_candidates(query, hint)
        except Exception:
            found = []
        if hint:
            found = apply_location_filter(hint, found) or found
        if found:
            others.append(found)
    if not others:
        return locations

    def near(candidate: dict, group: list[dict]) -> bool:
        mine = location_bbox(candidate)
        if mine is None:
            return False
        for other in group:
            theirs = location_bbox(other)
            if theirs is not None and bbox_gap_km(mine, theirs) <= MAX_MULTI_PLACE_BBOX_GAP_KM:
                return True
        return False

    kept = [c for c in locations if all(near(c, group) for group in others)]
    return kept or locations


def hint_is_a_known_place(hint: str) -> bool:
    try:
        return bool(filter_center_options(nominatim_search(hint, limit=3), max_results=1))
    except Exception:
        return False


def describe_unfound_place(query: str, region_hint: str = "") -> list[str]:
    """Why a place found nothing to download, and what to type instead.

    Nominatim knows plenty of places only as a point - most neighbourhoods,
    squares and stations - and a point has no boundary to download. "No results
    from Nominatim" told the user the name was wrong when it was not.
    """
    asked = f"{query}, {region_hint}" if region_hint else query
    try:
        points = filter_center_options(nominatim_search(asked, limit=10), max_results=1)
    except Exception:
        points = []
    if points:
        return [
            f'"{points[0].get("display_name", asked)}" is on OpenStreetMap only as a point, with no boundary to build inside.',
            f"Give it a radius instead: 2 km around {asked}",
        ]
    return [
        f'No place named "{asked}" was found on OpenStreetMap (Nominatim).',
        "Check the spelling, or add the state or country: College Park, Maryland",
    ]


def continue_multi_place_resolution(state: SessionState) -> bool:
    request = state.pending_request or {}
    names = state.pending_multi_place_names

    while state.pending_multi_place_index < len(names):
        index = state.pending_multi_place_index
        current_query = names[index]
        query, hint = name_and_hint(current_query)
        locations = resolve_place_locations(query, hint)
        if hint:
            locations = apply_location_filter(hint, locations) or locations
        if not locations:
            print_ui("Message", describe_unfound_place(query, hint))
            state.clear_active()
            return False
        with progress_spinner(f'  - Keeping the "{query}" candidates near the other places'):
            nearby = near_every_other_place(
                locations, state.resolved_multi_place_locations, names[index + 1:])
        narrowed = len(nearby) < len(locations)
        locations = nearby
        if len(locations) == 1:
            chosen = locations[0]
            if narrowed:
                ui.notice(
                    f"Place {index + 1}: the only {query} near the other places is "
                    f"{chosen.get('display_name', '')}"
                )
            else:
                ui.notice(
                    f"Only one location found after filtering for place {index + 1}: "
                    f"{chosen.get('display_name', '')}"
                )
            state.resolved_multi_place_locations.append(chosen)
            state.pending_multi_place_index += 1
            continue

        begin_location_selection(
            state=state,
            kind="multi_place",
            query=current_query,
            locations=locations,
            request=request,
            prompt_label=f"Multiple places found for place {state.pending_multi_place_index + 1}: {current_query}. Choose one:",
        )
        return False

    ok_gap, max_gap_km = multi_place_bbox_gap_ok(state.resolved_multi_place_locations)
    if not ok_gap:
        ui.notice(
            f"The selected places are too far apart for one combined bbox (max bbox gap: {max_gap_km:.1f} km).\n"
            f"Please choose nearby cities, use a direct bbox request, or build them separately.\n"
        )
        state.clear_active()
        return False

    with progress_spinner("  - Merging selected locations into one area"):
        area_spec = make_multi_place_area_spec(
            state.resolved_multi_place_locations,
            label=" + ".join(state.pending_multi_place_names),
        )
    flow_begin_build(state, area_spec, request)
    return True


def select_location(state: SessionState, chosen: dict) -> None:
    kind = state.pending_location_kind
    request = state.pending_request or {}

    if kind == "place":
        area_spec = make_place_area_spec(chosen)
        flow_begin_build(state, area_spec, request)
        return

    if kind == "center":
        center_label = chosen.get("display_name", state.pending_location_query or "center")
        try:
            lat = float(chosen.get("lat"))
            lon = float(chosen.get("lon"))
        except Exception:
            ui.notice("Selected center location has no usable coordinates.\n")
            state.clear_active()
            return
        radius_m = parse_radius_to_meters(request.get("radius") or "")
        if radius_m is None:
            ui.notice("Could not parse the radius for the point-radius request.\n")
            state.clear_active()
            return
        if radius_m <= 0:
            # A negative radius parses fine and then turns the bbox inside out,
            # so it has to be refused here rather than at the download.
            print_ui("Message", [
                f"A radius has to be greater than zero. You asked for: {request.get('radius')}",
                "Example: 10 km, 5 miles, 800 m.",
            ])
            state.clear_active()
            return
        area_spec = make_point_radius_area_spec(center_label, lat, lon, radius_m)
        flow_begin_build(state, area_spec, request)
        return

    if kind == "multi_place":
        state.resolved_multi_place_locations.append(chosen)
        state.pending_multi_place_index += 1
        continue_multi_place_resolution(state)
        return

    ui.notice("No pending location resolution is active.\n")
    state.clear_active()


def start_multi_place(state: SessionState, request: dict, names: list[str]) -> None:
    state.pending_request = dict(request)
    state.pending_location_kind = "multi_place"
    state.pending_multi_place_names = list(names)
    state.pending_multi_place_index = 0
    state.resolved_multi_place_locations = []
    continue_multi_place_resolution(state)


def select_location_placeholder(state: SessionState, request: dict, chosen: dict, kind: str) -> None:
    state.pending_request = dict(request)
    state.pending_location_kind = kind
    state.pending_location_query = request.get("center") or request.get("place") or ""
    select_location(state, chosen)
