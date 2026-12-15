# Copyright (c) 2026 — helper for co-sim / VTLAS batch runs.
"""Filter oversized CARLA / SUMO vehicle types (buses, vans, HGV, emergency trucks).

Used by ``bridge_helper`` (SUMO→CARLA spawn) and ``vtlas_videos.generate_videos``
(Traffic Manager NPC pool).  Matching is case-insensitive on blueprint / vtype id.

CARLA 0.9.15 常见大车 / 大巴类关键词参考工程内示例与蓝图命名习惯。
"""

from __future__ import annotations

from typing import Dict

# Exact SUMO vtype ids (from rou.xml / dynamic additions) → compact passenger car.
_SUMO_TYPE_REMAP: Dict[str, str] = {
    "vehicle.carlamotors.carlacola": "vehicle.chevrolet.impala",
    "vehicle.tesla.cybertruck": "vehicle.tesla.model3",
    "vehicle.volkswagen.t2": "vehicle.seat.leon",
    "vehicle.volkswagen.t2_2021": "vehicle.seat.leon",
    "vehicle.mercedes.sprinter": "vehicle.tesla.model3",
    "vehicle.mitsubishi.fusorosa": "vehicle.tesla.model3",
    "vehicle.carlamotors.european_hgv": "vehicle.chevrolet.impala",
    "vehicle.carlamotors.firetruck": "vehicle.tesla.model3",
    "vehicle.ford.ambulance": "vehicle.tesla.model3",
    "vehicle.nissan.patrol": "vehicle.chevrolet.impala",
    "vehicle.nissan.patrol_2021": "vehicle.chevrolet.impala",
}

# Substrings in blueprint / vtype id (lowercase) → treat as oversized.
# Keep specific tokens (avoid short tokens like ``bus`` alone → false positives).
_BLOCKED_SUBSTRINGS: tuple = (
    # Vans / buses / coaches (CARLA / custom names)
    "sprinter",
    "fusorosa",
    "minibus",
    "schoolbus",
    "citybus",
    "coach",
    "bendy",
    "aerobus",
    "ibusco",
    # Trucks & commercial
    "carlacola",
    "cybertruck",
    "european_hgv",
    "hgv",
    "carlamotors",
    "firetruck",
    "ambulance",
    "garbage",
    "wrecker",
    "tow_truck",
    "trailer",
    "tanker",
    "delivery_truck",
    "boxtruck",
    "iveco",
    "scania",
    "volkswagen.t2",
    "t2_2021",
    # Large SUVs
    "nissan.patrol",
    "patrol_2021",
)

_FALLBACK_COMPACT = "vehicle.tesla.model3"


def remap_sumo_vehicle_type(type_id: str) -> str:
    """Return a compact passenger ``type_id`` for CARLA spawn if input is oversized."""
    if type_id in _SUMO_TYPE_REMAP:
        return _SUMO_TYPE_REMAP[type_id]
    low = type_id.lower()
    for sub in _BLOCKED_SUBSTRINGS:
        if sub in low:
            return _FALLBACK_COMPACT
    return type_id


def is_oversized_vehicle_blueprint(bp_id: str) -> bool:
    """True if this CARLA vehicle blueprint should not be used as TM filler NPC."""
    low = bp_id.lower()
    if low in _SUMO_TYPE_REMAP:
        return True
    return any(sub in low for sub in _BLOCKED_SUBSTRINGS)
