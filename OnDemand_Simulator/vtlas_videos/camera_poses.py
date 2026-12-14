"""Camera pose presets per Town for VTLAS video generation.

Each entry returns a list of ``(camera_id, kind, transform_kwargs)`` tuples
where ``kind`` is one of:

  * ``"static"``  - camera fixed at ``transform_kwargs`` ("location", "rotation")
                     for the whole clip (good for roadside BEV / scenic shots).
  * ``"follow"``  - camera attached to an ego vehicle at the relative
                     ``transform_kwargs`` (good for dash-cam style).

The runner picks the requested camera id(s) from the per-Town list. If a Town
has no entry for a requested camera id, that scenario is skipped with a warning.

Coordinates were chosen by inspecting the Town in the editor / referencing
common CARLA spawn-point conventions; you can refine them with the
no_rendering_mode visualisation if you want extra precision.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

# (yaw is in degrees, CARLA convention: +X east, +Y south, +Z up)

# kind="static" => transform_kwargs has "location": (x, y, z), "rotation": (pitch, yaw, roll)
# kind="follow" => transform_kwargs has "location": (dx, dy, dz), "rotation": (pitch, yaw, roll)
#                    in the ego-vehicle local frame. dz>0 is above the car,
#                    dx>0 is forward (CARLA local frame).

CameraSpec = Tuple[str, str, Dict[str, Any]]

CAMERA_POSES: Dict[str, Dict[str, CameraSpec]] = {
    "Town01": {
        # Roadside birds-eye over a small intersection in Town01
        "bev": (
            "bev",
            "static",
            dict(
                location=(120.0, 195.0, 35.0),
                rotation=(-65.0, -90.0, 0.0),
            ),
        ),
        # Dashcam mounted on whatever vehicle the runner picks as ego
        "dashcam": (
            "dashcam",
            "follow",
            dict(
                location=(1.4, 0.0, 1.4),
                rotation=(-5.0, 0.0, 0.0),
            ),
        ),
    },

    "Town04": {
        # ---- ego-attached cameras (kind="follow") -------------------------
        # Sedan-height dashcam, just behind the windshield.
        "dashcam": (
            "dashcam",
            "follow",
            dict(location=(1.6, 0.0, 1.5), rotation=(-3.0, 0.0, 0.0)),
        ),
        # Truck/SUV-height dashcam, slightly higher and wider downward tilt.
        "dashcam_high": (
            "dashcam_high",
            "follow",
            dict(location=(0.5, 0.0, 2.4), rotation=(-10.0, 0.0, 0.0)),
        ),
        # 3rd-person "chase" camera 7m behind, 3.5m up — Cinematic / GTA-like.
        "chase": (
            "chase",
            "follow",
            dict(location=(-7.0, 0.0, 3.5), rotation=(-12.0, 0.0, 0.0)),
        ),
        # Driver-side mirror perspective — useful for lane-change studies.
        "side_mirror_l": (
            "side_mirror_l",
            "follow",
            dict(location=(0.5, -1.0, 1.2), rotation=(-2.0, 30.0, 0.0)),
        ),

        # ---- world-fixed cameras (kind="static") --------------------------
        # Original BEV over the highway straight section.
        "bev_highway": (
            "bev_highway",
            "static",
            dict(location=(-15.0, -210.0, 45.0), rotation=(-60.0, -90.0, 0.0)),
        ),
        # BEV over an overpass / interchange (different visual context).
        "bev_overpass": (
            "bev_overpass",
            "static",
            dict(location=(40.0, 60.0, 50.0), rotation=(-65.0, 180.0, 0.0)),
        ),
        # Low cinematic roadside oblique — like a roadside surveillance pole.
        "roadside_oblique": (
            "roadside_oblique",
            "static",
            dict(location=(-50.0, -200.0, 6.0), rotation=(-5.0, 90.0, 0.0)),
        ),
        # ---- more static viewpoints (Town04: highway + hills + interchange) --
        "bev_highway_alt": (
            "bev_highway_alt",
            "static",
            dict(location=(-88.0, -165.0, 52.0), rotation=(-58.0, 115.0, 0.0)),
        ),
        "bev_mountain": (
            "bev_mountain",
            "static",
            dict(location=(105.0, -88.0, 68.0), rotation=(-66.0, -35.0, 0.0)),
        ),
        "bev_interchange": (
            "bev_interchange",
            "static",
            dict(location=(28.0, 78.0, 46.0), rotation=(-62.0, 195.0, 0.0)),
        ),
        "roadside_east": (
            "roadside_east",
            "static",
            dict(location=(38.0, -158.0, 5.5), rotation=(-3.0, -95.0, 0.0)),
        ),
        "roadside_west": (
            "roadside_west",
            "static",
            dict(location=(-102.0, 22.0, 7.5), rotation=(-5.0, 78.0, 0.0)),
        ),
        "roadside_north": (
            "roadside_north",
            "static",
            dict(location=(-8.0, -248.0, 9.0), rotation=(-8.0, 88.0, 0.0)),
        ),
        "aerial_town04": (
            "aerial_town04",
            "static",
            dict(location=(5.0, -55.0, 118.0), rotation=(-86.0, -92.0, 0.0)),
        ),
        # ---- extra follow cameras (different distance / height) ------------
        "chase_far": (
            "chase_far",
            "follow",
            dict(location=(-14.0, 0.0, 4.8), rotation=(-14.0, 0.0, 0.0)),
        ),
        "chase_tight": (
            "chase_tight",
            "follow",
            dict(location=(-4.8, 0.0, 1.9), rotation=(-7.0, 0.0, 0.0)),
        ),
        "dashcam_low": (
            "dashcam_low",
            "follow",
            dict(location=(1.2, 0.0, 0.95), rotation=(-12.0, 0.0, 0.0)),
        ),
        "bev": (
            "bev_highway",
            "static",
            dict(location=(-15.0, -210.0, 45.0), rotation=(-60.0, -90.0, 0.0)),
        ),
    },

    "Town05": {
        # Town05 is a square grid downtown — pick a busy intersection.
        "bev": (
            "bev",
            "static",
            dict(
                location=(30.0, -90.0, 40.0),
                rotation=(-65.0, -90.0, 0.0),
            ),
        ),
        "dashcam": (
            "dashcam",
            "follow",
            dict(
                location=(1.4, 0.0, 1.4),
                rotation=(-5.0, 0.0, 0.0),
            ),
        ),
    },
}


def get(town: str, camera_id: str) -> CameraSpec:
    if town not in CAMERA_POSES:
        raise KeyError(f"No camera presets for town '{town}'.")
    if camera_id not in CAMERA_POSES[town]:
        raise KeyError(
            f"No camera id '{camera_id}' for town '{town}'. "
            f"Available: {list(CAMERA_POSES[town])}"
        )
    return CAMERA_POSES[town][camera_id]


def list_cameras(town: str) -> List[str]:
    return list(CAMERA_POSES.get(town, {}).keys())
