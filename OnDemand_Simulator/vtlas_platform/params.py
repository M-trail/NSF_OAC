"""Scenario parameters: the schema the web page renders, validation, and the
cache key.

Two requests with the same normalized parameters share one cache key, so a
scenario is simulated once and then served from the store.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any, Dict, List

import config

sys.path.insert(0, str(config.GENERATOR_DIR))
import camera_poses  # noqa: E402  (pure python, no carla import)
import weather_presets  # noqa: E402

TOWN = "Town04"

WEATHER_LABELS = {
    "clear_noon": "Clear, noon",
    "cloudy_noon": "Overcast, noon",
    "light_rain": "Light rain",
    "heavy_rain": "Heavy rain",
    "dense_fog": "Dense fog",
    "snow_like": "Snow (visual approximation)",
    "sunset_dust": "Low sun, dusty",
    "night_clear": "Clear night",
}

# Must match the ``tiers`` block in vtlas_videos/scenarios.yaml so stored
# library clips and on-demand renders mean the same thing by "light" etc.
TRAFFIC_TIERS = {
    "light": {"label": "Light", "traffic_scale": 1.4, "extra_vehicles": 160},
    "med": {"label": "Medium", "traffic_scale": 2.4, "extra_vehicles": 260},
    "heavy": {"label": "Heavy", "traffic_scale": 3.2, "extra_vehicles": 340},
}

CAMERA_LABELS = {
    "dashcam": "Dash cam",
    "dashcam_high": "Dash cam (high mount)",
    "dashcam_low": "Dash cam (low mount)",
    "chase": "Chase cam",
    "chase_tight": "Chase cam (close)",
    "chase_far": "Chase cam (far)",
    "side_mirror_l": "Left side mirror",
    "bev_highway": "Overhead: highway",
    "bev_highway_alt": "Overhead: highway (alt)",
    "bev_overpass": "Overhead: overpass",
    "bev_interchange": "Overhead: interchange",
    "bev_mountain": "Overhead: mountain road",
    "aerial_town04": "Aerial: whole town",
    "roadside_oblique": "Roadside pole (oblique)",
    "roadside_east": "Roadside pole (east)",
    "roadside_west": "Roadside pole (west)",
    "roadside_north": "Roadside pole (north)",
}

# "traffic" = follow-cams ride a random SUMO-controlled vehicle (how the
# stored library was made). Any other value spawns a dedicated
# CARLA-physics ego of that blueprint, which friction and speed act on.
VEHICLES = [
    ("traffic", "Any car in traffic (SUMO-driven)"),
    ("vehicle.tesla.model3", "Sedan: Tesla Model 3"),
    ("vehicle.lincoln.mkz_2020", "Sedan: Lincoln MKZ"),
    ("vehicle.nissan.patrol_2021", "SUV: Nissan Patrol"),
    ("vehicle.mercedes.sprinter", "Van: Mercedes Sprinter"),
    ("vehicle.carlamotors.carlacola", "Box truck"),
]

FRICTION = {"min": 0.10, "max": 1.00, "step": 0.05, "default": 1.00}
FRICTION_PRESETS = [
    {"label": "Dry", "value": 1.00},
    {"label": "Wet", "value": 0.70},
    {"label": "Snow", "value": 0.40},
    {"label": "Ice", "value": 0.20},
]
SPEED = {"min": 60, "max": 140, "step": 10, "default": 100}

DEFAULTS = {
    "weather": "clear_noon",
    "traffic": "light",
    "camera": "chase",
    "vehicle": "traffic",
    "friction": FRICTION["default"],
    "speed_pct": SPEED["default"],
}


def _camera_choices() -> List[Dict[str, str]]:
    poses = camera_poses.CAMERA_POSES[TOWN]
    out = []
    for cam_id, (resolved, kind, _) in poses.items():
        if cam_id != resolved:          # skip aliases such as "bev"
            continue
        out.append({
            "value": cam_id,
            "label": CAMERA_LABELS.get(cam_id, cam_id),
            "group": "Vehicle-mounted" if kind == "follow" else "Fixed",
        })
    return out


def schema() -> Dict[str, Any]:
    """What the page needs to draw the form."""
    return {
        "town": TOWN,
        "fields": {
            "weather": {
                "type": "choice", "label": "Weather",
                "choices": [{"value": k, "label": WEATHER_LABELS.get(k, k)}
                            for k in weather_presets.WEATHER_PRESETS],
            },
            "traffic": {
                "type": "choice", "label": "Traffic density",
                "choices": [{"value": k, "label": v["label"]}
                            for k, v in TRAFFIC_TIERS.items()],
            },
            "camera": {"type": "choice", "label": "Camera",
                       "choices": _camera_choices()},
            "vehicle": {"type": "choice", "label": "Ego vehicle",
                        "choices": [{"value": v, "label": l} for v, l in VEHICLES]},
            "friction": dict(FRICTION, type="range",
                             label="Tire-road friction (x dry)",
                             presets=FRICTION_PRESETS),
            "speed_pct": dict(SPEED, type="range",
                              label="Ego target speed (% of limit)"),
        },
        "defaults": dict(DEFAULTS),
        "render": {"warmup_s": config.WARMUP_S, "duration_s": config.DURATION_S,
                   "width": config.RENDER_WIDTH, "height": config.RENDER_HEIGHT,
                   "fps": config.RENDER_FPS},
    }


def _snap(value: Any, spec: Dict[str, Any], name: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if v != v or v < spec["min"] - 1e-9 or v > spec["max"] + 1e-9:
        raise ValueError(f"{name} must be between {spec['min']} and {spec['max']}")
    steps = round((v - spec["min"]) / spec["step"])
    return round(spec["min"] + steps * spec["step"], 2)


def normalize(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate user input and return canonical parameters (raises ValueError)."""
    if not isinstance(raw, dict):
        raise ValueError("parameters must be a JSON object")
    p = dict(DEFAULTS)
    p.update({k: raw[k] for k in DEFAULTS if k in raw and raw[k] is not None})

    if p["weather"] not in weather_presets.WEATHER_PRESETS:
        raise ValueError("unknown weather")
    if p["traffic"] not in TRAFFIC_TIERS:
        raise ValueError("unknown traffic density")
    if p["camera"] not in {c["value"] for c in _camera_choices()}:
        raise ValueError("unknown camera")
    if p["vehicle"] not in {v for v, _ in VEHICLES}:
        raise ValueError("unknown vehicle")
    p["friction"] = _snap(p["friction"], FRICTION, "friction")
    p["speed_pct"] = int(_snap(p["speed_pct"], SPEED, "speed_pct"))
    if p["vehicle"] == "traffic":
        # SUMO drives that vehicle; a TM speed setting would do nothing.
        p["speed_pct"] = SPEED["default"]
    return {"town": TOWN, **p}


def cache_key(params: Dict[str, Any]) -> str:
    blob = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(blob.encode()).hexdigest()[:20]


def scenario_kwargs(params: Dict[str, Any]) -> Dict[str, Any]:
    """Arguments for generate_videos.Scenario for one on-demand render."""
    tier = TRAFFIC_TIERS[params["traffic"]]
    return dict(
        town=params["town"],
        weather=params["weather"],
        traffic_scale=tier["traffic_scale"],
        extra_vehicles=tier["extra_vehicles"],
        traffic_tier=params["traffic"],
        cameras=[params["camera"]],
        width=config.RENDER_WIDTH,
        height=config.RENDER_HEIGHT,
        fps=config.RENDER_FPS,
        step_length=config.STEP_LENGTH,
        warmup_s=config.WARMUP_S,
        duration_s=config.DURATION_S,
        tag="ondemand",
        output_layout="flat",
        tire_friction_scale=float(params["friction"]),
        ego_blueprint="" if params["vehicle"] == "traffic" else params["vehicle"],
        ego_speed_pct=float(params["speed_pct"]),
    )


def describe(params: Dict[str, Any]) -> List[Dict[str, str]]:
    """Human-readable label/value rows for the run-details panel."""
    veh = dict(VEHICLES)
    cams = {c["value"]: c["label"] for c in _camera_choices()}
    rows = [
        ("Map", params["town"]),
        ("Weather", WEATHER_LABELS.get(params["weather"], params["weather"])),
        ("Traffic", TRAFFIC_TIERS[params["traffic"]]["label"]),
        ("Camera", cams.get(params["camera"], params["camera"])),
        ("Ego vehicle", veh.get(params["vehicle"], params["vehicle"])),
        ("Tire-road friction", f"{params['friction']:.2f} x dry"),
    ]
    if params["vehicle"] != "traffic":
        rows.append(("Ego target speed", f"{params['speed_pct']}% of limit"))
    return [{"label": a, "value": b} for a, b in rows]
