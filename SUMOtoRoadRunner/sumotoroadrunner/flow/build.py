"""
File: flow/build.py

Purpose:
- From a chosen area to a network: asking which roads when none were ticked,
  then running the build (generation/build.py) and reporting what it made.
"""

from __future__ import annotations

from ..shared import ui
from ..shared.state import Mode, SessionState
from ..generation.road_filter import (
    ROAD_PROFILES,
    format_road_options,
    resolve_road_request,
)
from ..generation.build import build_sumo_from_area
from ..generation.area import describe_area_size_problem
from ..generation.netconvert import (
    get_sumo_option_summary_lines,
    normalize_netconvert_options,
    resolve_netconvert_options,
)
from .output import print_ui, print_question


def describe_netconvert_options(options: list[str] | None) -> str:
    """One line saying how a build will make the network.

    What is named is what the build converts with, not what the request asked
    for. Since 2026-11-02 'roadrunner' is the one characteristic; the netconvert
    way's settings are fixed (generation/netconvert.py).
    """
    if "roadrunner" in resolve_netconvert_options(options):
        return "roadrunner  (the default: RoadRunner builds the .xodr, and the .net.xml is made from it)"
    return "netconvert with fixed settings, then fix_for_3d  (roadrunner switched off)"


def build_network_and_finish(
    state: SessionState,
    area_spec: dict,
    road_custom_filter: str,
    road_label: str,
    netconvert_options: list[str] | None = None,
) -> None:
    """Build the network and print a user-facing completion summary."""
    # The same guard runs in flow_begin_build, early enough that an impossible
    # area is not first asked a road question. It runs again here because this
    # is the only function that actually starts a build: answering the road
    # question builds from the parked area spec without passing through
    # flow_begin_build again, and a guard that depends on call order is one
    # refactor away from being no guard at all.
    size_problem = describe_area_size_problem(area_spec)
    if size_problem:
        print_ui("Area is out of range", size_problem)
        state.clear_active()
        return

    area_label = (area_spec or {}).get("label", "<unknown area>")
    netconvert_options = normalize_netconvert_options(netconvert_options)

    print_ui("Network generation", [
        "Creating SUMO network...",
        f"Location : {area_label}",
        f"Road     : {road_label}",
        f"Convert  : {describe_netconvert_options(netconvert_options)}",
    ])

    net_path = build_sumo_from_area(
        area_spec=area_spec,
        simplify=False,
        open_gui=state.open_gui,
        road=road_custom_filter,
        road_label=road_label,
        netconvert_options=netconvert_options,
    )

    state.last_completed_area_label = area_label
    state.last_completed_area_spec = dict(area_spec or {})
    state.last_completed_road_label = road_label
    state.last_completed_net_path = net_path
    state.last_completed_netconvert_options = list(netconvert_options)

    print_ui("Network generation completed", [
        "SUMO network was successfully created.",
        f"Location : {area_label}",
        f"Road     : {road_label}",
        f"Convert  : {describe_netconvert_options(netconvert_options)}",
        f"Output   : {net_path}",
    ])
    # The option list is what the conversion was, not what came of it, so the page
    # shows it folded.
    print_ui("SUMO options", get_sumo_option_summary_lines(netconvert_options), detail=True)

    session_reset_after_success(state)


# =========================
# ROAD HELPERS
# =========================

def ask_for_road(road_request: str, option_keys: list[str]) -> None:
    result = resolve_road_request(road_request)
    if result.get("status") == "ambiguous":
        lines = [result["question"], ""]
    else:
        lines = [f'I found a road request: "{road_request}". Please choose one of these options:', ""]

    lines.extend(format_road_options(option_keys))
    lines.extend(["", "Choose one of the listed options."])
    print_question("Road selection", lines)


def road_get_effective_request(state: SessionState) -> str:
    return (state.user_road_input or "").strip()


def road_apply_selected_key(state: SessionState, key: str) -> None:
    spec = _spec_from_key(key)
    if not spec:
        ui.notice(f"Unknown road key: {key}\n")
        ask_for_road(road_get_effective_request(state), state.road_options)
        return

    area_spec = state.pending_road_area_spec
    build_network_and_finish(
        state=state,
        area_spec=area_spec,
        road_custom_filter=spec["custom_filter"],
        road_label=spec["label"],
        netconvert_options=list(state.pending_netconvert_options),
    )


def _spec_from_key(key: str) -> dict | None:
    spec = ROAD_PROFILES.get(key)
    if not spec:
        return None
    highways = list(spec["highways"])
    return {
        "key": key,
        "label": spec["label"],
        "highways": highways,
        "custom_filter": f'["highway"~"^({"|".join(highways)})$"]',
    }


# =========================
# FROM AN AREA AND ITS ROADS TO A BUILD
# =========================

def session_reset_for_new_request(state: SessionState, area_request: dict) -> None:
    last_parsed_request = state.last_parsed_request
    state.clear_active()
    state.last_parsed_request = last_parsed_request
    state.selected_area_label = None
    state.user_area_input = (
        (area_request.get("place") or "")
        or ", ".join(area_request.get("places") or [])
        or (area_request.get("center") or "")
        or str(area_request.get("bbox") or "")
    )
    state.user_road_input = (area_request.get("road_request") or "").strip()


def session_reset_after_success(state: SessionState) -> None:
    last_parsed_request = state.last_parsed_request
    state.clear_all()
    state.last_parsed_request = last_parsed_request


def road_fields_from_request(road_input: str | dict | None) -> dict:
    """The road fields of a request (a dict from the form), or of a plain road string."""
    if isinstance(road_input, dict):
        return {
            "road_request": (road_input.get("road_request") or "").strip(),
            "road_profile": (road_input.get("road_profile") or "").strip(),
            "road_profile_options": list(road_input.get("road_profile_options") or []),
            "road_highways": list(road_input.get("road_highways") or []),
        }
    return {
        "road_request": (road_input or "").strip(),
        "road_profile": "",
        "road_profile_options": [],
        "road_highways": [],
    }


def flow_begin_build(state: SessionState, area_spec: dict, road_request: str | dict | None) -> None:
    # Every area mode arrives here, so this is the one place that has to ask
    # whether the area is a sane thing to download. Asking before the road
    # question means a hopeless area is not answered twice.
    size_problem = describe_area_size_problem(area_spec)
    if size_problem:
        print_ui("Area is out of range", size_problem)
        state.clear_active()
        return

    road_fields = road_fields_from_request(road_request)

    # The conversion characteristics belong to the request. They are parked on
    # the state only so that answering the road question still builds what the
    # form asked for.
    netconvert_options = normalize_netconvert_options(
        (road_request.get("netconvert_options") if isinstance(road_request, dict) else [])
        or []
    )
    state.pending_netconvert_options = list(netconvert_options)

    road_text = road_fields["road_request"]
    resolved = resolve_road_request(**road_fields)
    if resolved["status"] == "ambiguous":
        state.mode = Mode.AWAITING_ROAD
        state.road_options = resolved["options"]
        state.pending_road_area_spec = area_spec
        state.pending_netconvert_options = list(netconvert_options)
        state.selected_area_label = area_spec.get("label", state.selected_area_label)
        state.user_road_input = road_text
        ask_for_road(state.user_road_input, state.road_options)
        return

    build_network_and_finish(
        state=state,
        area_spec=area_spec,
        road_custom_filter=resolved["custom_filter"],
        road_label=resolved["label"],
        netconvert_options=netconvert_options,
    )
