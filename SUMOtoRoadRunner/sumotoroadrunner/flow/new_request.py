"""
File: flow/new_request.py

Purpose:
- From a request filled in on the form to an area: a bounding box is used as
  it is, a point and radius find their centre, and place names are searched on
  OpenStreetMap (Nominatim). When a search finds more than one candidate the
  user is asked which one (flow/places.py); otherwise the build starts
  (flow/build.py).
"""

from __future__ import annotations

from ..shared import ui
from ..shared.state import SessionState
from ..generation.area import (
    make_bbox_area_spec,
    make_place_area_spec,
    make_point_radius_area_spec,
    parse_bbox_text,
    parse_bbox_values,
    parse_lat_lon_text,
    parse_radius_to_meters,
)
from .output import print_ui, print_debug
from .places import (
    auto_filter_locations_from_request,
    begin_location_selection,
    resolve_place_locations,
    split_commas,
    place_lies_in,
    hint_is_a_known_place,
    describe_unfound_place,
    start_multi_place,
    select_location_placeholder,
)
from .center_point import resolve_center_locations, describe_unfound_center
from .build import session_reset_for_new_request, flow_begin_build
from .messages import describe_bbox_problem


def flow_start_new_request(state: SessionState, request: dict) -> None:
    session_reset_for_new_request(state, request)

    area_mode = (request.get("area_mode") or "unknown").strip()
    road_request = request

    if area_mode == "bbox":
        bbox = parse_bbox_values(request.get("bbox") or []) or parse_bbox_text(state.user_area_input)
        if bbox is None:
            print_ui("Message", describe_bbox_problem(request.get("bbox"), state.user_area_input))
            return
        area_spec = make_bbox_area_spec(bbox, label="custom_bbox")
        flow_begin_build(state, area_spec, road_request)
        return

    if area_mode == "point_radius":
        center_text = (request.get("center") or "").strip()
        radius_text = (request.get("radius") or "").strip()
        radius_m = parse_radius_to_meters(radius_text)
        if not center_text:
            print_ui("Message", [
                "A point-and-radius area needs a centre as well as a radius.",
                "Example: 10 miles around IAD.",
            ])
            return
        if radius_m is None:
            print_ui("Message", [
                f"That radius could not be read: {radius_text or '<empty>'}",
                "Give a number and a unit. Example: 10 km, 5 miles, 800 m.",
            ])
            return
        if radius_m <= 0:
            print_ui("Message", [
                f"A radius has to be greater than zero. You asked for: {radius_text}",
                "Example: 10 km, 5 miles, 800 m.",
            ])
            return

        direct_point = parse_lat_lon_text(center_text)
        if direct_point is not None:
            lat, lon = direct_point
            area_spec = make_point_radius_area_spec(center_text, lat, lon, radius_m)
            flow_begin_build(state, area_spec, road_request)
            return

        locations = resolve_center_locations(center_text)
        if not locations:
            print_ui("Message", describe_unfound_center(center_text))
            return
        if len(locations) == 1:
            select_location_placeholder(state, request, locations[0], kind="center")
            return

        begin_location_selection(
            state=state,
            kind="center",
            query=center_text,
            locations=locations,
            request=request,
            prompt_label=f"Multiple center points found for: {center_text}. Choose one:",
        )
        return

    if area_mode == "multi_place":
        place_names = [p for p in (request.get("places") or []) if p]
        if len(place_names) < 2:
            print_ui("Message", [
                f"A combined area needs two or more places, but {len(place_names)} came through"
                + (f": {', '.join(place_names)}" if place_names else "."),
                "Example: Seoul, Incheon.",
            ])
            return
        start_multi_place(state, request, place_names)
        return

    if area_mode == "place":
        place_query = (request.get("place") or "").strip()
        region_hint = (request.get("region_hint") or "").strip()
        if not place_query:
            ui.notice("No place could be resolved from that input.\n")
            return

        if region_hint:
            print_debug("Location hint", [
                f"Search place: {place_query}",
                f"Region hint: {region_hint}",
            ])
        locations = resolve_place_locations(place_query, region_hint)
        if not locations:
            print_ui("Message", describe_unfound_place(place_query, region_hint))
            return

        # A state or country nothing on the list lies in. The search falls back
        # to the name alone when the qualified one finds no boundary, and the
        # list that comes back is then every place of that name except the one
        # asked for: "Georgetown, Washington DC" offered Guyana, Kentucky and
        # Texas, because the DC Georgetown is a neighbourhood mapped as a point.
        # When the qualifier is itself a real place, those are not answers. When
        # it is not - a misspelt state - the list is still the best thing to show.
        # Read from the address, a part of the qualifier at a time: "D.C." is
        # "dc" there, and "Maryland, USA" is satisfied by Maryland alone.
        if (region_hint
                and not any(place_lies_in(c, part) for c in locations for part in split_commas(region_hint))
                and hint_is_a_known_place(region_hint)):
            print_ui("Message", describe_unfound_place(place_query, region_hint))
            return

        # The state / country field narrows the candidates before any are shown.
        locations = auto_filter_locations_from_request(request, locations)

        if len(locations) == 1:
            chosen = locations[0]
            ui.notice("Only one location found after filtering: " f"{chosen.get('display_name', '')}")
            area_spec = make_place_area_spec(chosen)
            flow_begin_build(state, area_spec, road_request)
            return

        begin_location_selection(
            state=state,
            kind="place",
            query=place_query,
            locations=locations,
            request=request,
            prompt_label="Multiple places found. Choose one:",
        )
        return

    print_ui("Message", [
        "No area was selected.",
        "Fill in a place, two or more places, a centre and radius, or four bbox values.",
    ])
