#!/usr/bin/env python3
"""Batch CARLA + SUMO co-simulation video generator for VTLAS demos.

Workflow per scenario:

    1. Connect to a CARLA server already running (Editor in Play, or a
       packaged CarlaUE4.sh -RenderOffScreen). The script does NOT start
       CARLA itself.
    2. ``client.load_world(town)`` to switch to the requested map.
    3. Apply synchronous mode + the requested weather preset.
    4. Spawn a SUMO instance loading examples/<town>.sumocfg with
       ``--scale <traffic_scale>``.
    5. Spawn one RGB camera per requested camera id (some attached to an
       ego vehicle, some static), each writing into its own mp4 via
       OpenCV's VideoWriter.
    6. Tick CARLA + SUMO in lockstep (re-using the existing
       SimulationSynchronization helper) for ``warmup_s + duration_s``
       seconds.
    7. Tear down sensors, vehicles and SUMO; move on.

The script is conservative about cleanup -- if you Ctrl+C in the middle,
it will still try to destroy any actors it spawned and stop SUMO.

Usage::

    export SUMO_HOME=/usr/share/sumo
    export CARLA_SUMO_DIR=$CARLA_ROOT/Co-Simulation/Sumo   # see below
    python generate_videos.py --scenarios scenarios.yaml --out output

The script needs CARLA's ``Co-Simulation/Sumo`` folder (``run_synchronization.py``,
``sumo_integration/`` and ``examples/``). It is found, in order, from the
``CARLA_SUMO_DIR`` environment variable, from the parent folder when this
folder sits inside ``Co-Simulation/Sumo``, or from ``$CARLA_ROOT``.
"""

from __future__ import annotations

import argparse
import inspect
import logging
import os
import sys
import time
import traceback
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import numpy as np
import yaml
from tqdm import tqdm

# ---------------------------------------------------------------------------
# Make the existing co-simulation helpers + carla importable.
# ---------------------------------------------------------------------------
def _find_sumo_dir() -> Path:
    """Locate CARLA's ``Co-Simulation/Sumo`` folder."""
    env = os.environ.get("CARLA_SUMO_DIR")
    if env:
        return Path(env).expanduser().resolve()
    parent = Path(__file__).resolve().parent.parent
    if (parent / "run_synchronization.py").is_file():
        return parent                      # this folder lives inside Co-Simulation/Sumo
    root = os.environ.get("CARLA_ROOT")
    if root:
        return Path(root).expanduser().resolve() / "Co-Simulation" / "Sumo"
    return parent


SUMO_DIR = _find_sumo_dir()
if not (SUMO_DIR / "run_synchronization.py").is_file():
    sys.exit(f"CARLA's Co-Simulation/Sumo folder was not found (looked in {SUMO_DIR}). "
             "Set CARLA_SUMO_DIR=<carla>/Co-Simulation/Sumo or CARLA_ROOT=<carla>.")
sys.path.append(str(SUMO_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

if "SUMO_HOME" in os.environ:
    sys.path.append(os.path.join(os.environ["SUMO_HOME"], "tools"))
else:
    sys.exit("SUMO_HOME is not set. `export SUMO_HOME=/usr/share/sumo` first.")

import carla  # noqa: E402  pylint: disable=import-error
import cv2  # noqa: E402

from sumo_integration.carla_simulation import CarlaSimulation  # noqa: E402
from sumo_integration.sumo_simulation import SumoSimulation  # noqa: E402
# Bundled copy; CARLA's stock sumo_integration package has no size filter.
from vehicle_size_filter import is_oversized_vehicle_blueprint  # noqa: E402

import traci  # noqa: E402

import weather_presets  # noqa: E402
import camera_poses  # noqa: E402


LOG = logging.getLogger("vtlas_videos")


# ---------------------------------------------------------------------------
# Scenario dataclass
# ---------------------------------------------------------------------------
@dataclass
class Scenario:
    town: str
    weather: str
    traffic_scale: float
    cameras: List[str]
    width: int
    height: int
    fps: int
    step_length: float
    warmup_s: float
    duration_s: float
    tag: str = ""
    extra_vehicles: int = 0
    extra_pedestrians: int = 0
    traffic_tier: str = "med"
    output_layout: str = "flat"
    # On-demand platform knobs. The defaults reproduce the original batch
    # behaviour exactly, so existing scenarios.yaml runs are unaffected.
    #   tire_friction_scale: multiplies every wheel's tire_friction on the
    #       CARLA-physics vehicles (Traffic Manager NPCs and a dedicated ego).
    #       SUMO-mirrored vehicles are kinematic and are not affected.
    #   ego_blueprint: "" keeps the old behaviour (follow-cams ride a
    #       SUMO-mirrored vehicle). A blueprint id spawns a dedicated
    #       CARLA-physics ego on Traffic Manager autopilot instead.
    #   ego_speed_pct: TM target speed of the dedicated ego, as a percentage
    #       of the posted speed limit.
    tire_friction_scale: float = 1.0
    ego_blueprint: str = ""
    ego_speed_pct: float = 100.0

    def filename(self, camera_id: str) -> str:
        bits = [self.town, self.weather, f"scale{self.traffic_scale:g}", camera_id]
        if self.tag:
            bits.append(self.tag)
        return "__".join(bits) + ".mp4"

    def rel_output_dir(self) -> Path:
        """Subdirectory under ``--out`` for classified outputs."""
        if self.output_layout == "flat":
            return Path()
        if self.output_layout == "by_weather":
            return Path(self.weather)
        if self.output_layout == "by_weather_traffic":
            return Path(self.weather) / self.traffic_tier
        if self.output_layout == "by_traffic_weather":
            return Path(self.traffic_tier) / self.weather
        return Path()


def _infer_traffic_tier_from_tag(tag: str) -> str:
    if not tag:
        return "med"
    parts = tag.split("_")
    if parts and parts[-1] in ("light", "med", "heavy"):
        return parts[-1]
    return "med"


def _expand_matrix(cfg: Dict[str, Any]) -> List[Scenario]:
    """Build scenarios from a Cartesian ``matrix`` block in the YAML."""
    defaults = cfg.get("defaults", {}) or {}
    mx = cfg.get("matrix") or {}
    if not mx:
        return []

    town = mx.get("town", defaults.get("town", "Town04"))
    weathers: List[str] = list(mx["weathers"])
    tiers: List[Dict[str, Any]] = list(mx["tiers"])
    packs: Dict[str, List[str]] = dict(mx["camera_packs"])
    out_layout = str(defaults.get("output_layout", "by_weather_traffic"))

    scenarios: List[Scenario] = []
    for weather in weathers:
        for tier_row in tiers:
            tier = str(tier_row["tier"])
            scale = float(tier_row["traffic_scale"])
            extra_v = int(tier_row["extra_vehicles"])
            for pack_name, cam_list in packs.items():
                tag = f"{weather}__{tier}__{pack_name}"
                merged = {**defaults, **tier_row}
                scenarios.append(Scenario(
                    town=town,
                    weather=weather,
                    traffic_scale=scale,
                    cameras=list(cam_list),
                    width=int(merged["width"]),
                    height=int(merged["height"]),
                    fps=int(merged["fps"]),
                    step_length=float(merged["step_length"]),
                    warmup_s=float(merged.get("warmup_s", 0.0)),
                    duration_s=float(merged["duration_s"]),
                    tag=tag,
                    extra_vehicles=extra_v,
                    extra_pedestrians=int(merged.get("extra_pedestrians", 0)),
                    traffic_tier=tier,
                    output_layout=out_layout,
                ))
    return scenarios


def load_scenarios(path: Path) -> List[Scenario]:
    with path.open("r") as fh:
        cfg = yaml.safe_load(fh)

    mx = cfg.get("matrix") or {}
    if mx.get("weathers") and mx.get("tiers") and mx.get("camera_packs"):
        return _expand_matrix(cfg)

    defaults = cfg.get("defaults", {}) or {}
    out_layout = str(defaults.get("output_layout", "flat"))
    scenarios: List[Scenario] = []
    for raw in cfg.get("scenarios", []):
        merged = {**defaults, **raw}
        tag = str(merged.get("tag", ""))
        tier = str(merged.get("traffic_tier", _infer_traffic_tier_from_tag(tag)))
        scenarios.append(Scenario(
            town=merged["town"],
            weather=merged["weather"],
            traffic_scale=float(merged.get("traffic_scale", 1.0)),
            cameras=list(merged["cameras"]),
            width=int(merged["width"]),
            height=int(merged["height"]),
            fps=int(merged["fps"]),
            step_length=float(merged["step_length"]),
            warmup_s=float(merged.get("warmup_s", 0.0)),
            duration_s=float(merged["duration_s"]),
            tag=tag,
            extra_vehicles=int(merged.get("extra_vehicles", 0)),
            extra_pedestrians=int(merged.get("extra_pedestrians", 0)),
            traffic_tier=tier,
            output_layout=str(merged.get("output_layout", out_layout)),
        ))
    return scenarios


def _ensure_traci_closed() -> None:
    """Close TraCI if a connection is still open.

    SUMO only allows one ``default`` TraCI connection. If ``sync.close()`` fails
    mid-way or is skipped, the next ``traci.start`` warns *Connection 'default'
    is already active* and SUMO may then die with *peer shutdown*.
    """
    try:
        traci.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sumo helper that injects --scale into the underlying traci.start call.
# We monkey-patch traci.start because SumoSimulation.__init__ has a lot of
# private bookkeeping we don't want to re-derive by subclassing.
# ---------------------------------------------------------------------------
def _patched_sumo_simulation(cfg_file: str, step_length: float, scale: float):
    """Return a SumoSimulation instance whose underlying SUMO run uses
    ``--scale``. We do this by temporarily monkey-patching traci.start so
    the args injected by SumoSimulation.__init__ get the extra flag."""
    _ensure_traci_closed()
    real_start = traci.start

    def patched_start(args, *a, **kw):
        new_args = list(args)
        # Insert --scale right after the binary so SUMO sees it before the
        # configuration file gets parsed.
        new_args.extend(["--scale", str(scale)])
        # If SUMO vehicles deadlock in queues, teleport them after this many
        # seconds stuck (short for our short clips; avoids frozen traffic on
        # the CARLA mirror side).
        new_args.extend(["--time-to-teleport", "90"])
        # CARLA-driven vehicles are placed with moveToXY every tick, and their
        # real collisions happen in CARLA. SUMO's default reaction (teleport the
        # vehicle) only fights the bridge: in a low-friction run it teleported
        # one CARLA vehicle every tick, and that SUMO process later segfaulted.
        new_args.extend(["--collision.action", "warn"])
        return real_start(new_args, *a, **kw)

    traci.start = patched_start
    try:
        sim = SumoSimulation(cfg_file, step_length, host=None, port=None,
                             sumo_gui=False, client_order=1)
    finally:
        traci.start = real_start
    return sim


def _tolerate_sumo_removals(sync) -> None:
    """Keep the co-simulation running when SUMO drops a CARLA-driven vehicle.

    SUMO can remove a vehicle that CARLA drives, e.g. a jam teleport past the
    end of its route when a car is stuck on a low-friction road. CARLA's bridge
    then fails in ``SumoSimulation.get_actor`` with ``KeyError: 79``. After each
    SUMO step this drops such pairs; the CARLA vehicle keeps driving without a
    SUMO twin.
    """
    sumo_sim = sync.sumo
    real_tick = sumo_sim.tick

    def tick() -> None:
        real_tick()
        for carla_id, sumo_id in list(sync.carla2sumo_ids.items()):
            res = traci.vehicle.getSubscriptionResults(sumo_id)
            if not res or traci.constants.VAR_TYPE not in res:
                sync.carla2sumo_ids.pop(carla_id, None)
                LOG.info("SUMO removed CARLA vehicle %s (%s); it continues "
                         "without a SUMO twin", carla_id, sumo_id)

    sumo_sim.tick = tick


# ---------------------------------------------------------------------------
# Frame queue per camera + writer thread is overkill; for 24 short clips
# we just write inline from the sensor callback.
# ---------------------------------------------------------------------------
class CameraRecorder:
    """Bundles a CARLA RGB sensor + cv2 VideoWriter."""

    def __init__(self, world: carla.World, blueprint_lib,
                 camera_id: str, kind: str, transform_kwargs: Dict[str, Any],
                 ego: Optional[carla.Actor],
                 width: int, height: int, fps: int, out_path: Path):
        self.camera_id = camera_id
        self.kind = kind
        self.out_path = out_path
        self.width = width
        self.height = height

        bp = blueprint_lib.find("sensor.camera.rgb")
        bp.set_attribute("image_size_x", str(width))
        bp.set_attribute("image_size_y", str(height))
        bp.set_attribute("fov", "90")
        bp.set_attribute("sensor_tick", "0.0")  # tick with world

        loc = transform_kwargs["location"]
        rot = transform_kwargs.get("rotation", (0.0, 0.0, 0.0))
        transform = carla.Transform(
            carla.Location(x=float(loc[0]), y=float(loc[1]), z=float(loc[2])),
            carla.Rotation(pitch=float(rot[0]), yaw=float(rot[1]), roll=float(rot[2])),
        )

        if kind == "static":
            self.sensor = world.spawn_actor(bp, transform)
        elif kind == "follow":
            if ego is None:
                raise RuntimeError(
                    f"Camera '{camera_id}' is 'follow' but no ego vehicle was found."
                )
            self.sensor = world.spawn_actor(bp, transform, attach_to=ego,
                                            attachment_type=carla.AttachmentType.Rigid)
        else:
            raise ValueError(f"Unknown camera kind '{kind}'")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        self.writer = cv2.VideoWriter(str(out_path), fourcc, fps, (width, height))
        if not self.writer.isOpened():
            raise RuntimeError(f"Could not open VideoWriter for {out_path}")

        self.frames_written = 0
        self.recording = False
        self.sensor.listen(self._on_image)

    def _on_image(self, image: carla.Image):
        if not self.recording:
            return
        # Image is BGRA uint8
        arr = np.frombuffer(image.raw_data, dtype=np.uint8)
        arr = arr.reshape((image.height, image.width, 4))[:, :, :3]
        self.writer.write(arr)
        self.frames_written += 1

    def start(self):
        self.recording = True

    def stop(self):
        self.recording = False

    def close(self):
        try:
            if self.sensor is not None and self.sensor.is_alive:
                self.sensor.stop()
                self.sensor.destroy()
        except Exception:
            LOG.exception("Failed to destroy sensor for %s", self.camera_id)
        finally:
            self.sensor = None
        try:
            self.writer.release()
        except Exception:
            LOG.exception("Failed to release writer for %s", self.camera_id)


# ---------------------------------------------------------------------------
# Per-scenario orchestration
# ---------------------------------------------------------------------------
def setup_world(client: carla.Client, town: str, step_length: float,
                weather_kwargs: Dict[str, float],
                current_town: Optional[str] = None,
                settle_after_load_s: float = 30.0,
                visited_towns: Optional[Set[str]] = None) -> carla.World:
    """Load (or reuse) a CARLA world for the given town.

    If the server is already on the requested town, we just grab it -- a
    fresh ``load_world`` on the same map is wasted (and slow) work.

    On a *first* visit to a town in this session we sleep
    ``settle_after_load_s`` seconds in async mode so UE4's background
    shader compiler can finish rebuilding the distance-field /
    primitive-scene caches. Spawning sensors before this finishes
    routinely SIGSEGVs the Editor render thread inside
    ``FDistanceFieldVolumeTexture::IsValidDistanceFieldVolume``.
    """
    if current_town == town:
        LOG.info("Reusing already-loaded world %s", town)
        world = client.get_world()
        is_fresh = False
    else:
        LOG.info("Loading world %s ... (this can take 20-60s)", town)
        world = client.load_world(town)
        try:
            world.wait_for_tick(20.0)
        except RuntimeError:
            LOG.warning("wait_for_tick timed out after load; continuing anyway")
        is_fresh = True

    if is_fresh:
        # Use a shorter settle on towns we've seen before in this session,
        # since the shader cache is now warm.
        if visited_towns is not None and town in visited_towns:
            wait_s = max(3.0, settle_after_load_s * 0.2)
        else:
            wait_s = settle_after_load_s
        if wait_s > 0:
            LOG.info(
                "Letting UE4 settle for %.1fs (shader compile / "
                "distance-field cache) before spawning sensors...", wait_s
            )
            deadline = time.monotonic() + wait_s
            # Stay in async mode and just nudge the world periodically so
            # the server keeps streaming snapshots. Do NOT spawn anything
            # while shaders are still compiling.
            while time.monotonic() < deadline:
                try:
                    world.wait_for_tick(2.0)
                except RuntimeError:
                    pass
                time.sleep(0.5)
        if visited_towns is not None:
            visited_towns.add(town)

    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = step_length
    world.apply_settings(settings)

    weather = carla.WeatherParameters(**weather_kwargs)
    world.set_weather(weather)
    world.tick()
    return world


def find_ego(carla_sim: CarlaSimulation,
             sumo_to_carla: Dict[int, int]) -> Optional[carla.Actor]:
    """Pick any actively-driving sumo->carla mirrored vehicle as ego."""
    for sumo_id, carla_id in sumo_to_carla.items():
        actor = carla_sim.get_actor(carla_id)
        if actor is not None and actor.type_id.startswith("vehicle"):
            return actor
    return None


def apply_tire_friction(vehicles: List[carla.Actor], scale: float) -> int:
    """Multiply each wheel's ``tire_friction`` by ``scale``.

    Only meaningful for vehicles whose physics CARLA simulates (Traffic
    Manager NPCs, a dedicated ego). Returns the number of vehicles changed.
    """
    if abs(scale - 1.0) < 1e-6:
        return 0
    changed = 0
    for actor in vehicles:
        if actor is None or not actor.is_alive:
            continue
        try:
            pc = actor.get_physics_control()
            wheels = pc.wheels
            for wheel in wheels:
                wheel.tire_friction = float(wheel.tire_friction) * scale
            pc.wheels = wheels
            actor.apply_physics_control(pc)
            changed += 1
        except Exception:
            LOG.debug("tire friction not applied to actor %s", actor.id)
    LOG.info("Tire friction x%.2f applied to %d/%d vehicles",
             scale, changed, len(vehicles))
    return changed


def spawn_dedicated_ego(client: carla.Client, world: carla.World,
                        blueprint_id: str, tm_port: int,
                        speed_pct: float) -> carla.Actor:
    """Spawn a CARLA-physics ego of ``blueprint_id`` on Traffic Manager
    autopilot, driving at ``speed_pct`` percent of the speed limit."""
    import random
    bp = world.get_blueprint_library().find(blueprint_id)
    bp.set_attribute("role_name", "hero")
    if bp.has_attribute("color"):
        bp.set_attribute("color", bp.get_attribute("color").recommended_values[0])
    spawn_points = world.get_map().get_spawn_points()
    random.shuffle(spawn_points)
    ego = None
    for sp in spawn_points[:60]:
        ego = world.try_spawn_actor(bp, sp)
        if ego is not None:
            break
    if ego is None:
        raise RuntimeError(f"Could not find a free spawn point for ego {blueprint_id}")
    tm = client.get_trafficmanager(tm_port)
    ego.set_autopilot(True, tm_port)
    # TM takes "percentage below the limit": 100 % -> 0, 120 % -> -20.
    tm.vehicle_percentage_speed_difference(ego, 100.0 - float(speed_pct))
    try:
        tm.auto_lane_change(ego, True)
    except Exception:
        pass
    LOG.info("Spawned dedicated ego %s (%s) at %.0f%% of the limit",
             ego.id, blueprint_id, speed_pct)
    return ego


class EgoMonitor:
    """Collision sensor + per-tick kinematics for the dedicated ego.

    Produces the per-run safety summary shown next to the video.
    """

    HARD_BRAKE_MPS2 = 4.0      # deceleration counted as hard braking
    COLLISION_MERGE_S = 1.0    # same partner within this window = one event

    def __init__(self, world: carla.World, ego: carla.Actor, step_length: float):
        self.ego = ego
        self.dt = step_length
        self.recording = False
        self.speeds: List[float] = []
        self.distance_m = 0.0
        self._last_loc = None
        self.collisions: List[Dict[str, Any]] = []
        self._last_hit: Dict[int, float] = {}
        bp = world.get_blueprint_library().find("sensor.other.collision")
        self.sensor = world.spawn_actor(bp, carla.Transform(), attach_to=ego)
        self.sensor.listen(self._on_collision)

    def _on_collision(self, event) -> None:
        if not self.recording:
            return
        other = event.other_actor
        other_id = other.id if other is not None else -1
        t = float(event.timestamp)
        if t - self._last_hit.get(other_id, -1e9) < self.COLLISION_MERGE_S:
            self._last_hit[other_id] = t
            return
        self._last_hit[other_id] = t
        imp = event.normal_impulse
        self.collisions.append({
            "t_s": round(len(self.speeds) * self.dt, 2),
            "with": other.type_id if other is not None else "unknown",
            "impulse_Ns": round((imp.x ** 2 + imp.y ** 2 + imp.z ** 2) ** 0.5, 1),
        })

    def sample(self) -> None:
        if not self.recording or not self.ego.is_alive:
            return
        v = self.ego.get_velocity()
        self.speeds.append((v.x ** 2 + v.y ** 2 + v.z ** 2) ** 0.5)
        loc = self.ego.get_location()
        if self._last_loc is not None:
            self.distance_m += loc.distance(self._last_loc)
        self._last_loc = loc

    def summary(self) -> Dict[str, Any]:
        sp = self.speeds
        window = max(1, int(round(0.25 / self.dt)))
        hard_brakes, braking = 0, False
        for i in range(window, len(sp)):
            decel = (sp[i - window] - sp[i]) / (window * self.dt)
            if decel > self.HARD_BRAKE_MPS2 and not braking:
                hard_brakes += 1
            braking = decel > self.HARD_BRAKE_MPS2
        return {
            "ego_type": self.ego.type_id if self.ego.is_alive else "",
            "samples": len(sp),
            "mean_speed_kmh": round(3.6 * sum(sp) / len(sp), 1) if sp else 0.0,
            "max_speed_kmh": round(3.6 * max(sp), 1) if sp else 0.0,
            "distance_m": round(self.distance_m, 1),
            "hard_brake_events": hard_brakes,
            "collisions": len(self.collisions),
            "collision_events": self.collisions[:20],
        }

    def close(self) -> None:
        try:
            if self.sensor is not None and self.sensor.is_alive:
                self.sensor.stop()
                self.sensor.destroy()
        except Exception:
            LOG.exception("Failed to destroy ego collision sensor")
        self.sensor = None


def spawn_extra_npc_vehicles(client: carla.Client, world: carla.World,
                             count: int, tm_port: int = 8010) -> List[carla.Actor]:
    """Spawn ``count`` extra autopilot NPC vehicles via the Traffic Manager.

    These are *not* mirrored to SUMO -- they exist purely in CARLA to fill
    out background traffic so the camera always has cars in frame. They
    drive themselves on autopilot and respect traffic lights.

    Returns the list of spawned actors so the caller can destroy them at
    scenario end.
    """
    if count <= 0:
        return []
    blueprint_lib = world.get_blueprint_library()
    vehicle_bps = list(blueprint_lib.filter("vehicle.*"))
    # Keep cars only -- bikes / motorbikes can ghost through SUMO actors.
    vehicle_bps = [bp for bp in vehicle_bps
                   if int(bp.get_attribute("number_of_wheels")) == 4]
    vehicle_bps = [bp for bp in vehicle_bps if not is_oversized_vehicle_blueprint(bp.id)]
    if not vehicle_bps:
        LOG.warning("No suitable NPC vehicle blueprints after filtering oversized types.")
        return []

    spawn_points = world.get_map().get_spawn_points()
    if not spawn_points:
        LOG.warning("No spawn points available for NPC vehicles.")
        return []

    import random
    random.shuffle(spawn_points)
    n = min(count, len(spawn_points))

    # The Traffic Manager port is configurable (--tm-port) because 8000 is
    # often held by another CARLA client on shared servers.
    tm = client.get_trafficmanager(tm_port)
    # Too aggressive (<~2m) + hundreds of vehicles ⇒ TM gridlock: every car
    # brakes for the one ahead and the whole network freezes mid-recording.
    # 2.5m still reads as dense traffic but keeps flow moving.
    tm.set_global_distance_to_leading_vehicle(2.5)
    tm.set_synchronous_mode(True)  # match world sync mode

    SpawnActor = carla.command.SpawnActor
    SetAutopilot = carla.command.SetAutopilot
    FutureActor = carla.command.FutureActor

    cmds = []
    for i in range(n):
        bp = random.choice(vehicle_bps)
        if bp.has_attribute("color"):
            color = random.choice(bp.get_attribute("color").recommended_values)
            bp.set_attribute("color", color)
        bp.set_attribute("role_name", "vtlas_npc")
        cmds.append(
            SpawnActor(bp, spawn_points[i])
            .then(SetAutopilot(FutureActor, True, tm_port))
        )

    spawned: List[carla.Actor] = []
    results = client.apply_batch_sync(cmds, do_tick=False)
    for r in results:
        if r.error:
            # Spawn collisions are routine -- some spawn points overlap
            # with SUMO-mirrored vehicles already at the same spot.
            continue
        actor = world.get_actor(r.actor_id)
        if actor is not None:
            spawned.append(actor)
    # Allow lane changes so jams can dissolve instead of freezing forever.
    for actor in spawned:
        try:
            tm.auto_lane_change(actor, True)
        except Exception:
            LOG.debug("auto_lane_change not applied for actor %s", actor.id)
    LOG.info("Spawned %d/%d extra NPC vehicles via Traffic Manager",
             len(spawned), n)
    return spawned


def destroy_actors(client: carla.Client, actors: List[carla.Actor]) -> None:
    if not actors:
        return
    cmds = [carla.command.DestroyActor(a) for a in actors if a is not None]
    try:
        client.apply_batch_sync(cmds, do_tick=False)
    except Exception:
        LOG.exception("Failed to batch-destroy %d NPCs", len(cmds))


def run_scenario(client: carla.Client, scenario: Scenario, out_dir: Path,
                 examples_dir: Path,
                 current_town: Optional[str] = None,
                 settle_after_load_s: float = 30.0,
                 visited_towns: Optional[Set[str]] = None,
                 tm_port: int = 8010,
                 progress_cb: Optional[Callable[[str, float], None]] = None,
                 ego_preroll_s: float = 5.0,
                 carla_host: str = "localhost",
                 carla_port: int = 2000) -> Dict[str, Any]:
    """Returns a small report dict for the scenario run.

    ``progress_cb(phase, fraction)`` is called with phase in
    {"loading", "warmup", "record"} so a caller can show live progress.
    """
    def _progress(phase: str, frac: float) -> None:
        if progress_cb is not None:
            try:
                progress_cb(phase, frac)
            except Exception:
                LOG.debug("progress callback failed", exc_info=True)

    _progress("loading", 0.0)
    cfg_path = examples_dir / f"{scenario.town}.sumocfg"
    if not cfg_path.exists():
        raise FileNotFoundError(
            f"Missing sumocfg for {scenario.town}: {cfg_path}. "
            f"Only Town01/Town04/Town05 are pre-built. "
            f"Use util/netconvert_carla.py to generate the rest."
        )

    weather_kwargs = weather_presets.get(scenario.weather)
    world = setup_world(client, scenario.town, scenario.step_length,
                        weather_kwargs, current_town=current_town,
                        settle_after_load_s=settle_after_load_s,
                        visited_towns=visited_towns)

    # SUMO must be started while sitting in the examples/ directory because
    # the sumocfg uses relative paths like net/Town04.net.xml.
    cwd_before = os.getcwd()
    os.chdir(examples_dir)
    sumo_sim: Optional[SumoSimulation] = None
    carla_sim: Optional[CarlaSimulation] = None
    sync = None
    recorders: List[CameraRecorder] = []
    extra_npcs: List[carla.Actor] = []
    dedicated_ego: Optional[carla.Actor] = None
    monitor: Optional[EgoMonitor] = None
    report: Dict[str, Any] = {"scenario": dict(scenario.__dict__), "videos": []}

    try:
        sumo_sim = _patched_sumo_simulation(
            cfg_file=str(cfg_path), step_length=scenario.step_length,
            scale=scenario.traffic_scale,
        )
        carla_sim = CarlaSimulation(carla_host, carla_port, scenario.step_length)
        # carla_simulation.py was set to 10.0 timeout.

        # SimulationSynchronization wires BridgeHelper offsets internally.
        from run_synchronization import SimulationSynchronization
        sync_kwargs: Dict[str, Any] = {}
        if "tm_port" in inspect.signature(SimulationSynchronization.__init__).parameters:
            sync_kwargs["tm_port"] = tm_port
        elif tm_port != 8000:
            # CARLA's stock run_synchronization.py always opens the Traffic
            # Manager on 8000; use the same port so there is a single TM.
            LOG.warning("run_synchronization.py has no tm_port argument; "
                        "using Traffic Manager port 8000 instead of %d", tm_port)
            tm_port = 8000
        sync = SimulationSynchronization(
            sumo_sim, carla_sim, tls_manager="none",
            sync_vehicle_color=False, sync_vehicle_lights=False,
            **sync_kwargs,
        )
        _tolerate_sumo_removals(sync)

        # Spawn extra CARLA-only NPCs *before* warmup so their autopilot
        # has a few seconds to spread them across the map. Their Traffic
        # Manager respects synchronous mode (set inside spawn helper).
        extra_npcs = spawn_extra_npc_vehicles(
            client, world, scenario.extra_vehicles, tm_port=tm_port
        )
        if abs(scenario.tire_friction_scale - 1.0) > 1e-6 and extra_npcs:
            sync.tick()  # physics control is only reliable after one tick
            apply_tire_friction(extra_npcs, scenario.tire_friction_scale)

        # Warm up: tick until at least one vehicle has been mirrored, plus
        # the configured warmup duration, then attach cameras and record.
        warmup_steps = int(scenario.warmup_s / scenario.step_length)
        record_steps = int(scenario.duration_s / scenario.step_length)

        LOG.info("Warmup ticks: %d, record ticks: %d, extra NPCs: %d",
                 warmup_steps, record_steps, len(extra_npcs))
        for i in tqdm(range(warmup_steps), desc=f"warmup {scenario.town}/{scenario.weather}",
                       leave=False):
            sync.tick()
            if i % 20 == 0:
                _progress("warmup", i / max(1, warmup_steps))

        if scenario.ego_blueprint:
            dedicated_ego = spawn_dedicated_ego(
                client, world, scenario.ego_blueprint, tm_port,
                scenario.ego_speed_pct,
            )
            sync.tick()
            apply_tire_friction([dedicated_ego], scenario.tire_friction_scale)
            # Let the ego pull away from its spawn point before filming.
            for _ in range(int(ego_preroll_s / scenario.step_length)):
                sync.tick()
            monitor = EgoMonitor(world, dedicated_ego, scenario.step_length)

        ego = (dedicated_ego if dedicated_ego is not None
               else find_ego(carla_sim, sync.sumo2carla_ids))
        if ego is None and extra_npcs:
            # Fall back to any extra NPC so follow-cams still get an ego.
            ego = next((a for a in extra_npcs if a.is_alive), None)
            if ego is not None:
                LOG.info("No SUMO-mirrored vehicle yet; using NPC %s as ego",
                         ego.id)

        blueprint_lib = world.get_blueprint_library()
        for cam_id in scenario.cameras:
            try:
                cam_id_resolved, kind, kwargs = camera_poses.get(scenario.town, cam_id)
            except KeyError as exc:
                LOG.warning("Skipping camera: %s", exc)
                continue
            if kind == "follow" and ego is None:
                LOG.warning(
                    "No ego vehicle available yet for follow-cam '%s' on %s; "
                    "skipping this camera.", cam_id, scenario.town
                )
                continue
            out_path = out_dir / scenario.rel_output_dir() / scenario.filename(cam_id_resolved)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            rec = CameraRecorder(
                world=world, blueprint_lib=blueprint_lib,
                camera_id=cam_id_resolved, kind=kind, transform_kwargs=kwargs,
                ego=ego if kind == "follow" else None,
                width=scenario.width, height=scenario.height, fps=scenario.fps,
                out_path=out_path,
            )
            recorders.append(rec)
            report["videos"].append({"camera": cam_id_resolved, "path": str(out_path)})

        if not recorders:
            LOG.warning("No cameras spawned for scenario %s/%s; skipping recording.",
                        scenario.town, scenario.weather)
            return report

        for rec in recorders:
            rec.start()
        if monitor is not None:
            monitor.recording = True

        for i in tqdm(range(record_steps),
                       desc=f"record {scenario.town}/{scenario.weather}",
                       leave=False):
            sync.tick()
            if monitor is not None:
                monitor.sample()
            if i % 20 == 0:
                _progress("record", i / max(1, record_steps))

        for rec in recorders:
            rec.stop()
        if monitor is not None:
            monitor.recording = False
            report["ego_metrics"] = monitor.summary()

        report["frames_per_camera"] = {r.camera_id: r.frames_written for r in recorders}
        return report

    finally:
        for rec in recorders:
            rec.close()
        if monitor is not None:
            monitor.close()
        if dedicated_ego is not None:
            destroy_actors(client, [dedicated_ego])
        # Destroy extra autopilot NPCs first so SimulationSynchronization.close
        # doesn't trip over them.
        try:
            destroy_actors(client, extra_npcs)
        except Exception:
            LOG.exception("Failed to destroy extra NPCs")
        if sync is not None:
            try:
                sync.close()
            except Exception:
                LOG.exception("Error during sync.close()")
        else:
            # e.g. CarlaSimulation failed after SUMO already started — still
            # release TraCI so the next scenario can traci.start().
            if carla_sim is not None:
                try:
                    carla_sim.close()
                except Exception:
                    pass
            if sumo_sim is not None:
                try:
                    sumo_sim.close()
                except Exception:
                    pass
        # Restore async mode so subsequent load_world calls don't deadlock
        # against a server still expecting synchronous ticks.
        try:
            settings = world.get_settings()
            settings.synchronous_mode = False
            settings.fixed_delta_seconds = None
            world.apply_settings(settings)
        except Exception:
            LOG.exception("Failed to restore async mode on world")
        try:
            tm = client.get_trafficmanager(tm_port)
            tm.set_synchronous_mode(False)
        except Exception:
            LOG.exception("Failed to reset traffic manager to async mode")
        # Flush a few async ticks so destroyed actors / TM state clear before
        # the next scenario (reduces "everything frozen" on later runs).
        try:
            w = client.get_world()
            for _ in range(8):
                w.tick()
        except Exception:
            LOG.exception("Post-scenario flush ticks failed")
        _ensure_traci_closed()
        os.chdir(cwd_before)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", default="scenarios.yaml",
                        help="Path to scenarios.yaml (default: ./scenarios.yaml)")
    parser.add_argument("--out", default="output",
                        help="Output directory for mp4s (default: ./output)")
    parser.add_argument("--carla-host", default="localhost")
    parser.add_argument("--carla-port", type=int, default=2000)
    parser.add_argument("--examples-dir",
                        default=str(SUMO_DIR / "examples"),
                        help="Directory containing <town>.sumocfg + net/ + rou/ + carlavtypes.rou.xml")
    parser.add_argument("--only", nargs="*",
                        help="Optional list of scenario tags to run (skip the rest)")
    parser.add_argument("--settle-seconds", type=float, default=30.0,
                        help="Seconds to wait in async mode after a fresh "
                             "load_world() so the UE4 Editor can finish "
                             "compiling shaders. Subsequent visits to the "
                             "same town in the same session use 20%% of this. "
                             "Increase to 60-90 if you still see "
                             "DistanceFieldVolumeTexture SIGSEGV. (default 30)")
    parser.add_argument("--output-layout",
                        choices=("flat", "by_weather", "by_weather_traffic",
                                 "by_traffic_weather"),
                        default=None,
                        help="Override YAML ``output_layout`` for all scenarios "
                             "(where to place mp4s under --out).")
    parser.add_argument("--warmup-s", type=float, default=None,
                        help="If set, overrides ``warmup_s`` from scenarios.yaml "
                             "for every scenario (seconds of co-sim ticks "
                             "before recording). Use e.g. 90 or 120 when "
                             "you need almost all SUMO departures to have "
                             "started.")
    parser.add_argument("--tm-port", type=int, default=8010,
                        help="Traffic Manager port (default 8010; any free "
                             "port works, 8000 is CARLA's usual default).")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    logging.basicConfig(level=args.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    scenarios_path = Path(args.scenarios).resolve()
    out_dir = Path(args.out).resolve()
    examples_dir = Path(args.examples_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    scenarios = load_scenarios(scenarios_path)
    if args.only:
        wanted = set(args.only)
        scenarios = [s for s in scenarios if s.tag in wanted]
    if args.warmup_s is not None:
        scenarios = [replace(s, warmup_s=float(args.warmup_s))
                     for s in scenarios]
        LOG.info("--warmup-s=%.1f overrides YAML for %d scenarios",
                 args.warmup_s, len(scenarios))
    if args.output_layout is not None:
        scenarios = [replace(s, output_layout=args.output_layout)
                     for s in scenarios]
        LOG.info("--output-layout=%s for %d scenarios",
                 args.output_layout, len(scenarios))
    if not scenarios:
        LOG.error("No scenarios to run.")
        return 1

    LOG.info("About to render %d scenarios into %s", len(scenarios), out_dir)

    def make_client() -> carla.Client:
        c = carla.Client(args.carla_host, args.carla_port)
        # 60s covers worst-case Town04/Town05 load on a cold UE4 Editor.
        c.set_timeout(60.0)
        return c

    client = make_client()
    LOG.info("CARLA server version: %s (client %s)",
             client.get_server_version(), client.get_client_version())

    failures: List[Tuple[Scenario, str]] = []
    current_town: Optional[str] = None
    visited_towns: Set[str] = set()
    for scenario in scenarios:
        LOG.info(
            "=== Scenario: %s / %s / scale=%.2f / subdir=%s / cams=%s ===",
            scenario.town, scenario.weather, scenario.traffic_scale,
            str(scenario.rel_output_dir() or "."), scenario.cameras,
        )
        try:
            report = run_scenario(client, scenario, out_dir, examples_dir,
                                  current_town=current_town,
                                  settle_after_load_s=args.settle_seconds,
                                  visited_towns=visited_towns,
                                  tm_port=args.tm_port,
                                  carla_host=args.carla_host,
                                  carla_port=args.carla_port)
            current_town = scenario.town
            LOG.info("done: %s", report.get("frames_per_camera", "(no recording)"))
        except KeyboardInterrupt:
            LOG.warning("Interrupted by user. Stopping batch.")
            break
        except RuntimeError as exc:
            # CARLA timeouts come through as RuntimeError. After one of
            # these the rpc client is in a bad state and any further call
            # can crash the process with an unhandled C++ exception, so we
            # rebuild the client and try this scenario one more time.
            LOG.warning("Scenario hit a CARLA RuntimeError: %s. "
                        "Rebuilding client and retrying once.", exc)
            try:
                client = make_client()
                _ = client.get_server_version()  # touch to verify connection
                # We don't trust current_town any more after a timeout.
                report = run_scenario(client, scenario, out_dir, examples_dir,
                                      current_town=None,
                                      settle_after_load_s=args.settle_seconds,
                                      visited_towns=visited_towns,
                                      tm_port=args.tm_port,
                                      carla_host=args.carla_host,
                                      carla_port=args.carla_port)
                current_town = scenario.town
                LOG.info("done (after retry): %s",
                         report.get("frames_per_camera", "(no recording)"))
            except Exception as exc2:
                tb = traceback.format_exc()
                LOG.error("Scenario failed even after retry: %s\n%s", exc2, tb)
                failures.append((scenario, f"{exc} ; retry: {exc2}"))
                # Reset town tracking; next scenario will re-load from scratch.
                current_town = None
        except Exception as exc:
            tb = traceback.format_exc()
            LOG.error("Scenario failed: %s\n%s", exc, tb)
            failures.append((scenario, str(exc)))
            current_town = None

    LOG.info("All done. Output dir: %s", out_dir)
    if failures:
        LOG.warning("%d scenarios failed:", len(failures))
        for s, msg in failures:
            LOG.warning("  - %s/%s: %s", s.town, s.weather, msg)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
