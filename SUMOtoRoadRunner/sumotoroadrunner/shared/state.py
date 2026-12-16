"""
File: shared/state.py

Purpose:
- Stores the state of the one session the web server keeps.

Flow:
- web/server.py creates one SessionState when it starts.
- The state records whether the session is idle, awaiting_location, or awaiting_road.
- While a question is open it holds the options on screen and the request they belong to.
- It also holds the result of a completed build until the turn has saved it into memory.

Main Components:
- Mode: the current step.
- SessionState: the selected area, the options on screen, the pending request and its
  conversion characteristics, and the completed build waiting to be saved.
- SessionState.clear_active(): clears the data of an open question.
- SessionState.clear_all(): clears the whole active session after a build or a reset.

Notes:
- This file only stores data. Location search, road selection, memory and the build
  are handled elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Mode(str, Enum):
    IDLE = "idle"
    AWAITING_LOCATION = "awaiting_location"
    AWAITING_ROAD = "awaiting_road"


@dataclass
class SessionState:
    # Whether a finished network is opened in SUMO GUI. The browser UI shows the
    # network itself, so the web server turns this off.
    open_gui: bool = True
    selected_area_label: str | None = None
    user_area_input: str = ""
    user_road_input: str = ""
    mode: Mode = Mode.IDLE

    location_options: list[dict] = field(default_factory=list)
    road_options: list[str] = field(default_factory=list)
    pending_road_area_spec: dict | None = None
    # Conversion characteristics the pending request asked for, kept across the
    # road question so the answer builds what the original request described.
    pending_netconvert_options: list[str] = field(default_factory=list)

    pending_request: dict | None = None
    pending_location_kind: str | None = None  # place | center | multi_place
    pending_location_query: str = ""
    pending_multi_place_names: list[str] = field(default_factory=list)
    pending_multi_place_index: int = 0
    resolved_multi_place_locations: list[dict] = field(default_factory=list)
    last_parsed_request: dict | None = None

    # Last completed build result, used by memory.py.
    last_completed_area_label: str = ""
    last_completed_area_spec: dict | None = None
    last_completed_road_label: str = ""
    last_completed_net_path: str = ""
    # As the request asked for them ("-roadrunner").
    last_completed_netconvert_options: list[str] = field(default_factory=list)

    def clear_active(self) -> None:
        self.location_options = []
        self.road_options = []
        self.pending_road_area_spec = None
        self.pending_netconvert_options = []
        self.pending_request = None
        self.pending_location_kind = None
        self.pending_location_query = ""
        self.pending_multi_place_names = []
        self.pending_multi_place_index = 0
        self.resolved_multi_place_locations = []
        self.last_parsed_request = None
        self.mode = Mode.IDLE

    def clear_all(self) -> None:
        self.clear_active()
        self.selected_area_label = None
        self.user_area_input = ""
        self.user_road_input = ""
