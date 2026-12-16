"""
File: simulation/rr_video.py

Purpose:
- RoadRunner plays a SUMO record (record.py) and films it, with no one at the
  screen: whole.mp4, the whole network from above at a slant, and close.mp4, the
  busiest junction of the window close up. Every second of either video is the
  same second of the SUMO run.

How (each point found on 2026-11-09 in the development checks twin_view_2611091 and
rr_video_2611091, where the frames were fitted and checked):
- ExportVideo films only a run RoadRunner itself started with its log switched
  on. A run started by our own client gave a one-frame video although the log
  RoadRunner held was whole. So RoadRunner starts the run (SimulateScenario),
  and the cars in its own scenario already belong to us: POOL cars, imported as
  CSV trajectories with an external-platform behaviour asset, and our client,
  registered as that platform, writes every one of them at every step.
  Each vehicle on the road in SUMO at that moment gets a pool car; the others
  wait 20 km south and 5 km down, where no camera draws them.
- The project's stock Behaviors/CARLA.rrbehavior is refused when the scenario is
  prepared ("'Platform Name' and 'Model location' must be provided"; its model
  location is empty). ensure_behaviour() writes Behaviors/SUMO_twin.rrbehavior:
  a copy with platform "SUMO", model location "sumo_record" and new ids. The
  asset is <name>.rrbehavior.rrmeta: a text header, then binary in which a
  string is an 8-byte little-endian length and its bytes.
- A new scenario ends at 60 s, and the command-line API cannot change that. The
  scenario starts from an imported OpenSCENARIO file holding only its end, as
  the replay template did. LoadScene after that import closes the scenario, so
  the build's .xodr is imported into the new scene (31 s for Riverdale Park).
  The scene and the scenario are saved in the RoadRunner project under short
  names (project_names(): sim_<build time>_<hash>, and _<cars> for the
  scenario) and loaded again by later runs; the files they are made from stay
  in simulations/<network>/roadrunner/. A scenario keeps its scene's path
  relative to itself, and saved under simulations/ with the long build prefix
  that path passed Windows' 260 characters and could not be opened.
- Cameras: vertical field of view 45 deg at 16:9, and nothing beyond about
  4,500 m is drawn. The follow camera stands HEIGHT above and DISTANCE
  (horizontally) from the actor and looks at it; its heading is not the
  actor's, whatever heading is written (it was the bearing from one point to
  the actor, and that point moved between sessions), so it cannot be aimed.
  The editor camera films wherever RoadRunner's view was left, and the front
  camera on a car in the sky gave either that or the car seen from its front.
  So both views use the follow camera on an anchor car 3 m under a junction,
  whose surface hides it from above; the picture is steady for the whole run.
- The whole view is planned for a camera looking north: the most slanting angle
  from 50 deg at which every lane point fits the frame (3 % margin) and lies
  nearer than 4,300 m, then the look-at point with the smallest range; the
  anchor goes under the junction nearest that point. The real heading may be
  10-20 deg off, so an edge of a large network can be cut; look at the video.
- Memory (2026-11-10): RoadRunner keeps every car of every step for the
  video, and once the run ends it needs about as much again to make the run
  filmable. 62 cars at RoadRunner's 0.02 s step (6,001 steps for 120 s) took
  it from 6 GB to 14 GB right after the run. Three runs from the web page
  failed so on a PC that long SUMO runs shared: started with under
  4 GB free, RoadRunner never had the run ready, and ExportVideo answered
  "Simulate the scenario first" for minutes. With free memory the same run
  filmed on the first try. So the step is STEP_S, 0.05 s: 2.5 times fewer
  steps, 20 video frames a second, and every other frame still lands on one
  of SUMO's 0.1 s samples. memory_now() goes into run.json before and after.
- Picture (2026-11-10): ExportVideo's only setting is the size, at most QUADHD
  (2560 x 1440); bitrate (4-5 Mbit/s at 0.02 s steps), frame rate (one frame a
  step) and drawing are RoadRunner's. Frames looked at 1:1 showed no compression
  damage: detail is set by the camera's distance. The whole view must hold the
  whole network (Riverdale Park: about 1.7 m a pixel, cars 2-3 px). The close
  view, from 160 m up and 160 m away, is about 330 m across at its junction,
  as wide as the 150 m circle the junction is chosen by; the picture's bottom
  edge is about 95 m before the junction and its top about 225 m beyond. Cars
  are about 35 px long; from 320 m at 1920 x 1080 they were about 13 px. Both
  videos are QUADHD.

Main Functions:
- film(): the whole job, from a fresh RoadRunner to two videos and its closing.
- plan_whole(), busiest_junction(), pool_size(): the planning, without RoadRunner.
"""

from __future__ import annotations

import csv
import hashlib
import math
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from pathlib import Path

from ..generation.roadrunner import api
from . import rr_proto

PLATFORM = "SUMO"
MODEL = "sumo_record"
BEHAVIOR = "Behaviors/SUMO_twin.rrbehavior"
# Pool cars: room for the most vehicles at once plus a tenth, in steps of 20 so later runs with a little more or
# less traffic reuse the same scenario. Two more are the camera anchors. Every pool car is in RoadRunner's log at
# every step whether it drives or waits, so the pool is kept no bigger than the traffic needs: 62 cars made about
# 300 MB of log for 120 s.
POOL_MIN, POOL_STEP, POOL_MAX = 20, 20, 400
# After a run RoadRunner takes some seconds to have its log ready, and ExportVideo waits only 5 s for it before
# answering "Simulate the scenario first" (2026-11-09: two runs from the web server, 59 s for 120 s of run, failed
# so; runs at 33 s were ready in time). It is asked again until it answers or this many seconds have passed.
EXPORT_WAIT_S = 240.0
NOT_READY = "Simulate the scenario first"
# RoadRunner's simulation step, and so the video's frame: 20 a second. Its own 0.02 s needed 14 GB for 62 cars
# and 120 s, and runs failed when the shared PC had less (see Memory above).
STEP_S = 0.05
ANCHORS = 2
SCENARIO_END_S = 3600.0            # the scenario's own end; a run is cut at the video's length before it
ANCHOR_Z = -3.0
WAIT = (0.0, -20000.0, -5000.0)    # waiting cars: this far from the network's middle (x, y) and this deep
VFOV_DEG, ASPECT, FAR_SAFE_M = 45.0, 16 / 9, 4300.0
RESOLUTION = "QUADHD"              # 2560 x 1440, the largest ExportVideo offers, for both videos
BUSY_RADIUS_M = 150.0              # the close view's junction has the most vehicles within this of it
CLOSE_HEIGHT_M = CLOSE_DISTANCE_M = 160.0   # at the junction about 167 m to each side: that circle's width
END_XOSC = """<?xml version="1.0" encoding="UTF-8"?>
<OpenSCENARIO>
  <FileHeader revMajor="1" revMinor="0" date="2026-11-09T00:00:00" description="scenario end only" author="SUMOtoRoadRunner"/>
  <ParameterDeclarations/>
  <CatalogLocations/>
  <RoadNetwork/>
  <Entities/>
  <Storyboard>
    <Init><Actions/></Init>
    <Story name="story">
      <Act name="act">
        <ManeuverGroup maximumExecutionCount="1" name="group"><Actors selectTriggeringEntities="false"/></ManeuverGroup>
        <StartTrigger><ConditionGroup><Condition name="start" delay="0" conditionEdge="none"><ByValueCondition><SimulationTimeCondition value="0" rule="greaterThan"/></ByValueCondition></Condition></ConditionGroup></StartTrigger>
      </Act>
    </Story>
    <StopTrigger><ConditionGroup><Condition name="end" delay="0" conditionEdge="none"><ByValueCondition><SimulationTimeCondition value="{end}" rule="greaterThan"/></ByValueCondition></Condition></ConditionGroup></StopTrigger>
  </Storyboard>
</OpenSCENARIO>
"""


class VideoError(RuntimeError):
    pass


def memory_now() -> dict:
    """Free memory of the PC and RoadRunner's own (GB), for run.json: the PC is shared with long SUMO runs, and a
    run that failed has to say how much room RoadRunner had."""
    out = {}
    try:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                       [(name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free",
                                                                "virtual_total", "virtual_free", "extended")]
        status = Status()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            out["free GB"] = round(status.free / 2 ** 30, 1)
    except (AttributeError, OSError):
        pass
    try:
        import subprocess
        line = subprocess.run(["tasklist", "/FI", "IMAGENAME eq AppRoadRunner.exe", "/FO", "CSV", "/NH"],
                              capture_output=True, text=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        if line.startswith('"'):
            kb = "".join(ch for ch in line.split('","')[-1] if ch.isdigit())
            out["RoadRunner GB"] = round(int(kb) / 2 ** 20, 1) if kb else None
    except (OSError, ValueError):
        pass
    return out


# ---------------------------------------------------------------- planning (no RoadRunner)
def pool_size(most_at_once: int) -> int:
    needed = math.ceil(most_at_once * 1.1)
    size = max(POOL_MIN, math.ceil(needed / POOL_STEP) * POOL_STEP)
    if size > POOL_MAX:
        raise VideoError(f"{most_at_once} vehicles at once in the video's window; RoadRunner is given at most "
                         f"{POOL_MAX} cars. Ask for fewer vehicles an hour, or film an earlier window.")
    return size


def _basis(theta: float, psi: float):
    v = (math.cos(theta) * math.cos(psi), math.cos(theta) * math.sin(psi), -math.sin(theta))
    r = (math.sin(psi), -math.cos(psi), 0.0)
    u = (r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0])
    return v, r, u


def _in_frame(points, G, theta, psi, R, margin=0.03) -> bool:
    v, r, u = _basis(theta, psi)
    C = (G[0] - R * v[0], G[1] - R * v[1], G[2] - R * v[2])
    tv = math.tan(math.radians(VFOV_DEG) / 2) * (1 - 2 * margin)
    th = tv * ASPECT
    for p in points:
        q = (p[0] - C[0], p[1] - C[1], p[2] - C[2])
        depth = q[0] * v[0] + q[1] * v[1] + q[2] * v[2]
        if (depth <= 1 or abs(q[0] * r[0] + q[1] * r[1] + q[2] * r[2]) >= th * depth
                or abs(q[0] * u[0] + q[1] * u[1] + q[2] * u[2]) >= tv * depth):
            return False
    return True


def _max_depth(points, G, theta, psi, R) -> float:
    v, _, _ = _basis(theta, psi)
    C = (G[0] - R * v[0], G[1] - R * v[1], G[2] - R * v[2])
    return max((p[0] - C[0]) * v[0] + (p[1] - C[1]) * v[1] + (p[2] - C[2]) * v[2] for p in points)


def _hull(points):
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def plan_whole(lanes: list[dict], psi_deg: float = 90.0) -> dict | None:
    """The most slanting view (50-89 deg down, heading PSI) that shows every lane point within the frame and the
    far limit, and at that angle the look-at point with the smallest range. None when nothing fits."""
    points = [(x, y, 0.0) for x, y in _hull([(round(lane["p"][k], 1), round(lane["p"][k + 1], 1))
                                             for lane in lanes for k in range(0, len(lane["p"]), 2)])]
    mid = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
    psi = math.radians(psi_deg)

    def best_at(th_deg, centre, rng, step):
        th, out = math.radians(th_deg), None
        n = int(round(rng / step))
        for i in range(-n, n + 1):
            for k in range(-n, n + 1):
                G = (centre[0] + i * step, centre[1] + k * step, 0.0)
                lo, hi = 100.0, 20000.0
                if not _in_frame(points, G, th, psi, hi):
                    continue
                for _ in range(18):
                    m = (lo + hi) / 2
                    lo, hi = (lo, m) if _in_frame(points, G, th, psi, m) else (m, hi)
                if _max_depth(points, G, th, psi, hi) < FAR_SAFE_M and (out is None or hi < out[2]):
                    out = (G, th_deg, hi)
        return out

    found = None
    for th_deg in range(50, 90):
        found = best_at(float(th_deg), mid, 1200.0, 100.0)
        if found:
            break
    if not found:
        return None
    for q in range(-4, 1):
        f = best_at(found[1] + q * 0.25, found[0], 150.0, 20.0)
        if f:
            found = f
            break
    G, th_deg, R = found
    return {"look at": [round(G[0], 1), round(G[1], 1)], "angle deg": th_deg, "planned heading deg": psi_deg,
            "range m": round(R, 1), "height": round(R * math.sin(math.radians(th_deg)), 1),
            "distance": round(R * math.cos(math.radians(th_deg)), 1)}


def junctions(net_path: str, min_area: float) -> list[tuple[str, float, float, float]]:
    out = []
    for j in ET.parse(net_path).getroot().iter("junction"):
        if j.get("type") in ("internal", "dead_end") or not j.get("shape"):
            continue
        sh = [tuple(float(v) for v in p.split(",")[:2]) for p in j.get("shape").split()]
        area = abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(sh, sh[1:] + sh[:1]))) / 2
        if area >= min_area:
            out.append((j.get("id"), float(j.get("x")), float(j.get("y")), area))
    return out


def busiest_junction(net_path: str, record, start_s: float, seconds: float, radius: float = BUSY_RADIUS_M) -> dict:
    """The junction (200 m2 or more) with the most vehicle samples within RADIUS in the window, 1 s apart."""
    js = junctions(net_path, 200.0) or junctions(net_path, 0.0)
    if not js:
        raise VideoError("the network has no junction to film close up")
    counts = [0] * len(js)
    for s in range(int(seconds) + 1):
        cars = [(x, y) for x, y, *_ in record.cars_at(start_s + s).values()]
        for k, (_, jx, jy, _) in enumerate(js):
            counts[k] += sum(1 for x, y in cars if (x - jx) ** 2 + (y - jy) ** 2 < radius * radius)
    k = max(range(len(js)), key=lambda i: counts[i])
    jid, x, y, area = js[k]
    return {"junction": jid, "x": round(x, 2), "y": round(y, 2), "area m2": round(area), "samples": counts[k]}


def plan_views(net_path: str, record, start_s: float, seconds: float) -> dict:
    plan = plan_whole(record.lanes)
    if plan is None:
        raise VideoError("no camera RoadRunner can place shows this whole network within its 4,500 m drawing "
                         "limit; the network is too large for one picture")
    gx, gy = plan["look at"]
    wid, wx, wy, warea = min(junctions(net_path, 100.0) or junctions(net_path, 0.0),
                             key=lambda q: (q[1] - gx) ** 2 + (q[2] - gy) ** 2)
    busy = busiest_junction(net_path, record, start_s, seconds)
    return {
        "whole": {"file": "whole.mp4", "resolution": RESOLUTION, "plan": plan,
                  "camera": {"mode": "follow", "height": plan["height"], "distance": plan["distance"]},
                  "junction": {"junction": wid, "x": round(wx, 2), "y": round(wy, 2), "area m2": round(warea)},
                  "anchor": [wx, wy, ANCHOR_Z]},
        "close": {"file": "close.mp4", "resolution": RESOLUTION,
                  "camera": {"mode": "follow", "height": CLOSE_HEIGHT_M, "distance": CLOSE_DISTANCE_M},
                  "junction": busy, "anchor": [busy["x"], busy["y"], ANCHOR_Z]},
    }


# ---------------------------------------------------------------- RoadRunner
def ensure_behaviour() -> str:
    """Our external-platform behaviour asset in the RoadRunner project, made once from the stock CARLA one."""
    folder = api.project_dir() / "Assets" / "Behaviors"
    target = folder / (Path(BEHAVIOR).name + ".rrmeta")
    if target.is_file():
        return "there"
    source = folder / "CARLA.rrbehavior.rrmeta"
    if not source.is_file():
        raise VideoError(f"{source} is missing; it comes with every RoadRunner project")
    data = source.read_bytes()

    def string(raw: bytes) -> bytes:
        return len(raw).to_bytes(8, "little") + raw

    old = string(b"CARLA") + string(b"")
    if data.count(old) != 1:
        raise VideoError(f"{source} is not as expected (platform CARLA, empty model location)")
    data = data.replace(old, string(PLATFORM.encode()) + string(MODEL.encode()))
    for found in sorted(set(re.findall(rb"\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}", data))):
        data = data.replace(found, ("{" + str(uuid.uuid4()) + "}").encode())
    target.write_bytes(data)
    return "made"


def project_names(prefix: str, cars: int) -> tuple[str, str]:
    """Short names for the scene and the scenario in the RoadRunner project: sim_<build time>_<4 hex of the
    prefix> and the same with the number of cars. A scenario keeps its scene's path relative to itself; saved in
    simulations/ with the build's long prefix, that path came to 291 characters ("../" five times and back down
    into Documents), and RoadRunner could not open it (2026-11-09: "Unable to open file for reading"), past
    Windows' 260. In the project's own Scenarios and Scenes folders it is "../Scenes/<name>.rrscene"."""
    match = re.search(r"_(\d{10})$", prefix)
    tag = (match.group(1) if match else "x") + "_" + hashlib.sha1(prefix.encode("utf-8")).hexdigest()[:4]
    return f"sim_{tag}", f"sim_{tag}_{cars}"


def build_scenario(xodr_path: str, work_dir: Path, scene_name: str, scenario_name: str, pool: int, hidden) -> None:
    """The scenario: OpenSCENARIO end, the build's .xodr as its scene (read as the build reads it back), POOL cars
    with the external behaviour, waiting where `hidden(k)` says. The scene and the scenario are saved in the
    RoadRunner project by name; the files they are made from stay in WORK_DIR."""
    folder = work_dir
    folder.mkdir(parents=True, exist_ok=True)
    xosc = folder / f"scenario_end_{int(SCENARIO_END_S)}s.xosc"
    xosc.write_text(END_XOSC.replace("{end}", f"{SCENARIO_END_S:g}"), encoding="utf-8")
    api.call("Import", {"file_path": str(xosc), "format_name": "OpenSCENARIO XML"}, timeout=600)
    api.call("Import", {"file_path": os.path.abspath(xodr_path), "format_name": "OpenDRIVE",
                        **api.XODR_IMPORT_SETTINGS}, timeout=3600)
    try:
        api.call("ChangeWorldSettings", {"clear_world_projection": True}, timeout=600)
    except api.RoadRunnerError as error:
        if "no initial world origin" not in str(error):
            raise
    api.call("SaveScene", {"file_path": scene_name}, timeout=1800)
    pool_dir = folder / f"pool_{pool}"
    pool_dir.mkdir(exist_ok=True)
    for k in range(pool):
        hx, hy, _ = hidden(k)
        path = pool_dir / f"pool_{k:03d}.csv"
        with open(path, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time", "x", "y", "z", "yaw", "pitch", "roll"])
            for t in (0.0, 1.0):
                writer.writerow([f"{t:.1f}", f"{hx:.3f}", f"{hy:.3f}", "0", "0", "0", "0"])
        api.call("Import", {"file_path": str(path), "format_name": "CSV Trajectory",
                            "csv_trajectory_settings.actor_attributes.name": f"pool_{k:03d}",
                            "csv_trajectory_settings.actor_attributes.behavior_asset_path": BEHAVIOR,
                            "csv_trajectory_settings.spawn_time.value": 0.0,
                            "csv_trajectory_settings.enable_spatial_filter.value": False})
    api.call("SaveScenario", {"file_path": scenario_name})


def _pose(proto, base, x, y, z, yaw=0.0, pitch=0.0, speed=0.0):
    """base's runtime at (x, y, z) heading yaw, nose up pitch (forward = column 1, up = column 2)."""
    new = proto.actor_pb2.ActorRuntime()
    new.CopyFrom(base)
    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    fwd, up = (cy * cp, sy * cp, sp), (-cy * sp, -sy * sp, cp)
    right = (fwd[1] * up[2] - fwd[2] * up[1], fwd[2] * up[0] - fwd[0] * up[2], fwd[0] * up[1] - fwd[1] * up[0])
    m = new.pose.matrix
    for col, vec, w in ((m.col0, right, 0.0), (m.col1, fwd, 0.0), (m.col2, up, 0.0), (m.col3, (x, y, z), 1.0)):
        col.x, col.y, col.z, col.w = vec[0], vec[1], vec[2], w
    new.velocity.x, new.velocity.y, new.velocity.z = speed * fwd[0], speed * fwd[1], speed * fwd[2]
    return new


class Writer:
    """Our client, the external platform of the pool cars: at every step, the vehicles of the record at START + t
    on pool cars, the rest waiting, and the anchors under their junctions. The last len(anchors) pool cars by
    name are the anchors."""

    def __init__(self, proto, api_stub, record, start_s, anchors, hidden):
        self.proto, self.stub, self.record, self.start_s = proto, api_stub, record, start_s
        self.anchors, self.hidden = anchors, hidden
        self.res = {"steps": 0, "errors": [], "most cars at once": 0}
        self.ready = threading.Event()

    def run(self) -> None:
        pb, stub = self.proto.cosim_pb2, self.stub
        try:
            cid = stub.RegisterClient(pb.RegisterClientRequest(name="sumotoroadrunner_simulation",
                                                               client_version="1")).client_id
            profile = pb.ClientProfile(external_platform=pb.ExternalPlatform(platform_name=PLATFORM),
                                       synchronous=True, timeout_milliseconds=60000, simulate_actors=True)
            stream = stub.SubscribeEvents(pb.SubscribeEventsRequest(client_id=cid, client_profile=profile))
            self.ready.set()
            pool, slot_of, free, anchor_ids = [], {}, [], []
            busy, first = 0.0, None
            for event in stream:
                kind = event.WhichOneof("type")
                if kind == "simulation_step_event":
                    t = event.simulation_step_event.elapsed_time_seconds
                    t_in = time.perf_counter()
                    first = first or t_in
                    try:
                        rt = {a.id: a for a in stub.GetRuntimeActors(pb.GetRuntimeActorsRequest()).actor_runtime}
                        writes = {}
                        if not pool:
                            pool = [i for _, i in sorted((a.actor_spec.name, a.actor_spec.id) for a in
                                                         stub.GetActors(pb.GetActorsRequest()).actors
                                                         if a.actor_spec.WhichOneof("type") == "vehicle_spec")]
                            anchor_ids = pool[len(pool) - len(self.anchors):]
                            pool = pool[:len(pool) - len(self.anchors)]
                            free = list(pool)
                            self.res["pool"] = len(pool)
                            self.res["anchor actors"] = anchor_ids
                            for k, aid in enumerate(pool):
                                writes[aid] = _pose(self.proto, rt[aid], *self.hidden(k))
                        shown = self.record.cars_at(self.start_s + t)
                        for car in [c for c in slot_of if c not in shown]:
                            aid = slot_of.pop(car)
                            free.append(aid)
                            writes[aid] = _pose(self.proto, rt[aid], *self.hidden(pool.index(aid)))
                        for car, (x, y, z, yaw, pitch, speed) in sorted(shown.items()):
                            if car not in slot_of:
                                if not free:
                                    continue
                                slot_of[car] = free.pop(0)
                            writes[slot_of[car]] = _pose(self.proto, rt[slot_of[car]], x, y, z, yaw, pitch, speed)
                        for aid, (ax, ay, az) in zip(anchor_ids, self.anchors):
                            writes[aid] = _pose(self.proto, rt[aid], ax, ay, az)
                        stub.SetRuntimeActors(pb.SetRuntimeActorsRequest(actor_runtime=list(writes.values())))
                        self.res["most cars at once"] = max(self.res["most cars at once"], len(slot_of))
                        self.res["steps"] += 1
                        self.res["last step s"] = t
                    except Exception as exc:  # noqa: BLE001 - recorded; SetReady is still sent
                        if len(self.res["errors"]) < 10:
                            self.res["errors"].append(f"{type(exc).__name__}: {exc}"[:200])
                    busy += time.perf_counter() - t_in
                if event.need_set_ready:
                    stub.SetReady(pb.SetReadyRequest(client_id=cid))
                if kind == "simulation_stop_event":
                    self.res["stop"] = " ".join(str(event.simulation_stop_event.cause).split())[:300]
                    break
            # Where a slow run's time went: our client's own work, or RoadRunner between our steps.
            self.res["client busy s"] = round(busy, 1)
            self.res["first to last step s"] = round(time.perf_counter() - first, 1) if first else 0.0
        except Exception as exc:  # noqa: BLE001 - reported by film()
            self.res["failed"] = f"{type(exc).__name__}: {exc}"[:300]
            self.ready.set()


def _export(folder: Path, view: dict, anchor_id: str) -> None:
    api.call("SetCameraMode", {"follow_mode.focus_actor_id": int(anchor_id),
                               "follow_mode.height": view["camera"]["height"],
                               "follow_mode.distance": view["camera"]["distance"]}, timeout=60)
    target = folder / view["file"]
    if target.exists():
        target.unlink()
    t0 = time.time()
    tries = 0
    while True:
        tries += 1
        try:
            api.call("ExportVideo", {"folder_path": str(folder), "file_name": Path(view["file"]).stem,
                                     "video_resolution": f"VIDEO_RESOLUTION_{view['resolution']}"}, timeout=7200)
            break
        except api.RoadRunnerError as error:
            if NOT_READY not in str(error):
                raise VideoError(f"RoadRunner did not export {view['file']}: {error}") from error
            if time.time() - t0 > EXPORT_WAIT_S:
                memory = memory_now()
                raise VideoError(
                    f"RoadRunner never had the run ready to film ({tries} tries in {time.time() - t0:.0f} s; it kept "
                    f"answering '{NOT_READY}'). This is what happens when the PC runs short of memory: after a run "
                    f"RoadRunner needs about twice the memory it ran with. Now RoadRunner holds "
                    f"{memory.get('RoadRunner GB', '?')} GB and {memory.get('free GB', '?')} GB are free. Close "
                    f"other programs, or ask for less traffic or a shorter video, and run it again.") from error
            time.sleep(5)
    view["export tries"] = tries
    view["export s"] = round(time.time() - t0, 1)
    if not target.is_file() or target.stat().st_size == 0:
        raise VideoError(f"RoadRunner exported no video at {target}")
    view["bytes"] = target.stat().st_size


def film(prefix: str, net_path: str, xodr_path: str, record, start_s: float, seconds: float,
         run_folder: Path, roadrunner_dir: Path, step=None) -> dict:
    """RoadRunner from a fresh start to whole.mp4 and close.mp4 in RUN_FOLDER, closed again at the end, also on
    failure. STEP(name) is a context manager for each part (ui.spinner), or None."""
    step = step or (lambda name: nullcontext())
    views = plan_views(net_path, record, start_s, seconds)
    pool = pool_size(record.most_at_once)
    mx, my = (record.bounds[0] + record.bounds[2]) / 2, (record.bounds[1] + record.bounds[3]) / 2

    def hidden(k):
        return mx + WAIT[0] + (k - (pool + ANCHORS) / 2) * 8.0, my + WAIT[1], WAIT[2]

    out = {"views": views, "pool": pool, "seconds": {}}
    proto = rr_proto.load()
    scene_name, scenario_name = project_names(prefix, pool + ANCHORS)
    scenario = api.project_dir() / "Scenarios" / f"{scenario_name}.rrscenario"
    out["roadrunner project"] = {"scene": scene_name, "scenario": scenario_name}
    out["memory"] = {"before": memory_now()}
    with step("Starting RoadRunner (any RoadRunner open now is closed first)"):
        t0 = time.time()
        api.fresh_start()
        out["seconds"]["start"] = round(time.time() - t0, 1)
    try:
        with step("Preparing the RoadRunner scenario"):
            t0 = time.time()
            out["behaviour asset"] = ensure_behaviour()
            if scenario.is_file():
                api.call("LoadScenario", {"file_path": scenario_name}, timeout=1800)
                out["scenario"] = f"{scenario_name} (loaded)"
            else:
                build_scenario(xodr_path, roadrunner_dir, scene_name, scenario_name, pool + ANCHORS, hidden)
                out["scenario"] = f"{scenario_name} (made)"
            api.call("PrepareSimulation", timeout=600)
            channel = rr_proto.channel()
            stub = proto.cosim_api_pb2_grpc.CoSimulationApiStub(channel)
            pb = proto.cosim_pb2
            world = stub.DownloadScenario(pb.DownloadScenarioRequest()).world_actor.actor_spec.world_spec
            external = {b.id for b in world.behaviors if b.HasField("external_behavior")}
            vehicles = [a for a in world.actors if a.actor_spec.WhichOneof("type") == "vehicle_spec"]
            ours = sum(1 for a in vehicles if a.actor_spec.behavior_id in external)
            if ours != len(vehicles) or len(vehicles) != pool + ANCHORS:
                raise VideoError(f"the scenario has {len(vehicles)} cars, {ours} of them ours; expected "
                                 f"{pool + ANCHORS}. Delete {scenario} to have it made again.")
            settings = stub.GetSimulationSettings(pb.GetSimulationSettingsRequest()).simulation_settings
            settings.max_simulation_time = seconds
            settings.step_size = STEP_S
            settings.is_pacer_on = False                   # as fast as it goes: the video keeps its own clock
            settings.enable_runtime_log = True
            stub.SetSimulationSettings(pb.SetSimulationSettingsRequest(simulation_settings=settings))
            out["step s"] = settings.step_size
            out["seconds"]["scenario"] = round(time.time() - t0, 1)
        with step("RoadRunner plays the SUMO record"):
            t0 = time.time()
            writer = Writer(proto, stub, record, start_s, [tuple(views["whole"]["anchor"]),
                                                            tuple(views["close"]["anchor"])], hidden)
            thread = threading.Thread(target=writer.run, daemon=True)
            thread.start()
            writer.ready.wait(60)
            time.sleep(2)
            api.call("SimulateScenario", {"blocking.value": True, "enable_runtime_log.value": True}, timeout=7200)
            thread.join(120)
            out["client"] = writer.res
            out["seconds"]["run"] = round(time.time() - t0, 1)
            out["memory"]["after the run"] = memory_now()
            if writer.res.get("failed"):
                raise VideoError(f"our client stopped: {writer.res['failed']}")
            if writer.res["steps"] < seconds / max(out["step s"], 1e-3) * 0.95:
                raise VideoError(f"RoadRunner ran {writer.res['steps']} steps of the {seconds:g} s asked for "
                                 f"({writer.res.get('stop', '')})")
        anchors = writer.res.get("anchor actors") or []
        for (name, view), anchor_id in zip(views.items(), anchors):
            label = "the whole network" if name == "whole" else "the busiest junction"
            with step(f"Exporting the video of {label}"):
                _export(run_folder, view, anchor_id)
        out["seconds"]["export"] = round(sum(v.get("export s", 0) for v in views.values()), 1)
        out["memory"]["after the videos"] = memory_now()
    except Exception as exc:
        exc.film = out                  # what was done and measured before it stopped, for run.json
        raise
    finally:
        api.close()
    return out
