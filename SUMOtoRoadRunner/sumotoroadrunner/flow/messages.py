"""
File: flow/messages.py

Purpose:
- What the user is told when the area on the form is missing or cannot be read.
"""

from __future__ import annotations


BBOX_FIELD_NAMES = ("west", "south", "east", "north")
BBOX_HINT = "A bbox is four numbers: west south east north.  Example: -77.2 38.8 -76.9 39.0"


def _as_float(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def describe_bbox_problem(values, user_text: str = "") -> list[str]:
    """Say what is wrong with a bounding box, rather than that one is missing.

    A bbox is the one area a user can get almost right - three numbers instead
    of four, a field left blank, latitude typed into a longitude column - and
    "no area was selected" answers none of those.
    """
    raw = list(values or [])

    if not raw:
        if (user_text or "").strip():
            return [f"No bounding box could be read from: {user_text.strip()}", BBOX_HINT]
        return ["No bounding box was given.", BBOX_HINT]

    shown = " ".join(str(value) for value in raw)
    if len(raw) != 4:
        return [
            f"A bbox needs four numbers, but {len(raw)} came through: {shown}",
            BBOX_HINT,
        ]

    unreadable = [(name, value) for name, value in zip(BBOX_FIELD_NAMES, raw)
                  if _as_float(value) is None]
    if unreadable:
        return [
            "These bbox values are not numbers:",
            *[f"  {name} = {value!r}" for name, value in unreadable],
            BBOX_HINT,
        ]

    west, south, east, north = [_as_float(value) for value in raw]
    out_of_range = []
    for name, value, low, high in (
        ("west", west, -180.0, 180.0),
        ("east", east, -180.0, 180.0),
        ("south", south, -90.0, 90.0),
        ("north", north, -90.0, 90.0),
    ):
        if not low <= value <= high:
            out_of_range.append(f"  {name} = {value} is outside {low:.0f}..{high:.0f}")
    if out_of_range:
        return [
            "These bbox values are out of range:",
            *out_of_range,
            "Each pair is longitude first, then latitude.",
            BBOX_HINT,
        ]

    return [f"That bounding box could not be read: {shown}", BBOX_HINT]


def describe_missing_area(selection: dict, request: dict) -> list[str]:
    """Name the field that is missing or malformed, not just the area as a whole.

    A bbox that could not be read has already been dropped by the time the
    request is assembled, so the raw fields are what this reads.
    """
    selection = selection or {}
    area_mode = (request.get("area_mode") or "").strip()

    if area_mode == "bbox":
        return describe_bbox_problem(selection.get("bbox"))

    if area_mode == "point_radius":
        return [
            "A point-and-radius area needs a centre as well as a radius.",
            "Example: 10 miles around IAD.",
        ]

    if area_mode == "multi_place":
        names = [str(name).strip() for name in (selection.get("places") or []) if str(name).strip()]
        return [
            f"A combined area needs two or more places, but {len(names)} came through.",
            "Example: Seoul, Incheon.",
        ]

    if area_mode == "place":
        return [
            "No place name was given.",
            "Example: College Park, with Maryland in the state field.",
        ]

    return [
        "No area was selected.",
        "Fill in a place, two or more places, a centre and radius, or four bbox values.",
    ]
