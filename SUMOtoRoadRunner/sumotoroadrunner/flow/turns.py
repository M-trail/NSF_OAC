"""
File: flow/turns.py

Purpose:
- The two kinds of turn the browser sends. run_selection_turn takes the filled-in
  Generation form; run_choice_turn takes the number of the option picked when the
  program has asked a question (which place, which roads).
- Both are read as they are: a form already says what it means, and a choice is a
  number from a list the program itself put on screen.
"""

from __future__ import annotations

from ..shared import ui
from ..shared.state import Mode, SessionState
from ..shared.memory import save_interaction
from ..generation.road_filter import ROAD_PROFILES
from ..generation.netconvert import normalize_netconvert_options
from .output import reset_user_interface_block, print_ui
from .common import common_request_has_explicit_area
from .messages import describe_missing_area
from .new_request import flow_start_new_request
from .places import select_location
from .build import ask_for_road, road_apply_selected_key, road_get_effective_request

AREA_MODES = ("place", "point_radius", "bbox", "multi_place")


def empty_request() -> dict:
    """The fields a request carries from the form to the build."""
    return {
        "area_mode": "unknown",
        "place": "",
        "region_hint": "",
        "places": [],
        "center": "",
        "radius": "",
        "bbox": [],
        "road_request": "",
        "road_profile": "",
        "road_profile_options": [],
        "road_highways": [],
        "netconvert_options": [],
    }


def build_request_from_selection(selection: dict) -> dict:
    """Turn the filled-in fields into a request for flow_start_new_request()."""
    selection = selection or {}
    request = empty_request()

    area_mode = str(selection.get("area_mode") or "").strip()
    request["area_mode"] = area_mode if area_mode in AREA_MODES else "unknown"

    request["place"] = str(selection.get("place") or "").strip()
    request["region_hint"] = str(selection.get("region_hint") or "").strip()
    request["places"] = [str(name).strip() for name in (selection.get("places") or [])
                         if str(name).strip()]
    request["center"] = str(selection.get("center") or "").strip()
    request["radius"] = str(selection.get("radius") or "").strip()
    try:
        bbox = [float(value) for value in (selection.get("bbox") or [])]
    except (TypeError, ValueError):
        bbox = []
    request["bbox"] = bbox if len(bbox) == 4 else []

    profile = str(selection.get("road_profile") or "").strip()
    highways = [str(h).strip().lower() for h in (selection.get("road_highways") or [])
                if str(h).strip()]
    if profile in ROAD_PROFILES:
        request["road_profile"] = profile
    elif highways:
        request["road_profile"] = "custom"
        request["road_highways"] = highways
    else:
        # Nothing ticked is a question, not a default: the program asks which roads.
        request["road_profile"] = "ambiguous"
        request["road_profile_options"] = list(ROAD_PROFILES)

    request["netconvert_options"] = normalize_netconvert_options(
        selection.get("netconvert_options"))
    return request


def describe_selection(request: dict) -> str:
    """One line naming what was selected, for the turn echo and for memory."""
    area_mode = request.get("area_mode") or "unknown"
    if area_mode == "place":
        area = ", ".join(part for part in (request.get("place"), request.get("region_hint")) if part)
    elif area_mode == "multi_place":
        area = " + ".join(request.get("places") or [])
    elif area_mode == "point_radius":
        area = f'{request.get("radius")} around {request.get("center")}'
    elif area_mode == "bbox":
        # A bbox that could not be read has already been dropped, so echoing the
        # empty list back as a bare "bbox" reads as though nothing was typed.
        values = request.get("bbox") or []
        area = ("bbox " + " ".join(str(value) for value in values)) if values else "bbox <not readable>"
    else:
        area = "<no area>"

    road = request.get("road_profile") or ""
    if road == "custom":
        road = "|".join(request.get("road_highways") or [])
    elif road == "ambiguous":
        road = "<not chosen>"

    parts = [f"area {area}", f"road {road or '<not chosen>'}"]
    options = request.get("netconvert_options") or []
    if options:
        parts.append("convert " + ", ".join(options))
    return "selection: " + " | ".join(parts)


def run_selection_turn(state: SessionState, selection: dict) -> Mode:
    """One turn submitted as the filled-in Generation form. Returns the previous mode."""
    previous_mode = state.mode
    request = build_request_from_selection(selection)
    text = describe_selection(request)

    state.current_user_input = text
    reset_user_interface_block()
    try:
        state.last_parsed_request = dict(request)
        print_ui("Selection", [
            "Building from the fields you filled in.",
            f"Request  : {text}",
        ])
        if not common_request_has_explicit_area(request):
            print_ui("Message", describe_missing_area(selection, request))
            return previous_mode
        flow_start_new_request(state, request)
    finally:
        save_turn_to_memory(state, text, previous_mode)
    return previous_mode


def run_choice_turn(state: SessionState, index: int) -> Mode:
    """One turn that answers the question on screen with option number `index` (from 1).

    The page draws the options as buttons from the session state, so the number
    always refers to the list the program asked about.
    """
    previous_mode = state.mode
    text = f"option {index}"
    state.current_user_input = text
    reset_user_interface_block()
    try:
        if state.mode == Mode.AWAITING_LOCATION:
            choose_location(state, index)
        elif state.mode == Mode.AWAITING_ROAD:
            choose_road(state, index)
        else:
            print_ui("Message", ["No question is waiting for an answer. Fill in the form, then Build."])
    finally:
        save_turn_to_memory(state, text, previous_mode)
    return previous_mode


def choose_location(state: SessionState, index: int) -> None:
    if not 1 <= index <= len(state.location_options):
        print_ui("Message", [f"There is no option {index}. Choose one of the places listed."])
        return
    chosen = state.location_options[index - 1]
    print_ui("Location selection", [f"Selected option {index}: {chosen.get('display_name', '')}"])
    select_location(state, chosen)


def choose_road(state: SessionState, index: int) -> None:
    if state.pending_road_area_spec is None:
        print_ui("Message", ["No area is waiting for a road selection. Fill in the form, then Build."])
        state.clear_active()
        return
    if not 1 <= index <= len(state.road_options):
        ui.notice("Invalid road option number.\n")
        ask_for_road(road_get_effective_request(state), state.road_options)
        return
    road_apply_selected_key(state, state.road_options[index - 1])


def save_turn_to_memory(state: SessionState, text: str, previous_mode: Mode) -> None:
    """Write what this turn produced into session memory, then clear the carriers."""
    if text:
        save_interaction(
            user_input=text,
            parsed_request=state.last_parsed_request,
            previous_state=previous_mode.value,
            current_state=state.mode.value,
            resolved_area=state.last_completed_area_label,
            resolved_road=state.last_completed_road_label,
            network_path=state.last_completed_net_path,
            location_options=state.location_options if state.mode == Mode.AWAITING_LOCATION else None,
            location_query=state.pending_location_query if state.mode == Mode.AWAITING_LOCATION else "",
            road_context=state.user_road_input,
            area_spec=state.last_completed_area_spec,
            netconvert_options=state.last_completed_netconvert_options if state.last_completed_net_path else [],
        )
    state.last_completed_area_label = ""
    state.last_completed_area_spec = None
    state.last_completed_road_label = ""
    state.last_completed_net_path = ""
    state.last_completed_netconvert_options = []
