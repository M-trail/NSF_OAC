"""
File: simulation/pipeline.py

Purpose:
- One simulation, start to end, as one turn of the web UI: the traffic
  schedule, the SUMO run, RoadRunner playing it and filming it, the
  side-by-side page. Each part reports through shared/ui (blocks and spinner
  steps), the way a build does, so the browser shows it as it happens.

Main Functions:
- run_simulation(prefix, schedule, window): returns the run's summary, which is
  also written as run.json in the run folder. A failure is written there too
  and then raised, so whatever was made before it (the SUMO run) stays.
"""

from __future__ import annotations

import json
import os
import time
import traceback

from ..shared import ui
from ..shared.paths import get_default_out_dir
from . import runs
from .page import write_page
from .record import Record
from .rr_video import film
from .schedule import Schedule, VideoWindow, make_demand, run_sumo


class SimulationError(RuntimeError):
    pass


def network_paths(prefix: str) -> tuple[str, str]:
    if not prefix or "/" in prefix or "\\" in prefix or prefix.startswith("."):
        raise SimulationError(f"not a network name: {prefix!r}")
    out_dir = get_default_out_dir()
    net, xodr = os.path.join(out_dir, prefix + ".net.xml"), os.path.join(out_dir, prefix + ".xodr")
    if not os.path.isfile(net):
        raise SimulationError(f"there is no network {prefix}.net.xml in {out_dir}")
    if not os.path.isfile(xodr):
        raise SimulationError(f"the network {prefix} has no .xodr beside it, so RoadRunner has nothing to load")
    size = os.path.getsize(xodr) * runs.MAP_PER_XODR
    if size >= 0.95 * runs.MAP_LIMIT_BYTES:
        raise SimulationError(
            f"{prefix} is too large for one RoadRunner simulation: its map would be about {size / 1e6:.1f} MB, and "
            f"RoadRunner sends its simulator at most {runs.MAP_LIMIT_BYTES / 1e6:.1f} MB (compiled into it). "
            "Build a smaller area: about 12 km2 of major roads fits (Riverdale Park, Maryland: 15.5 MB).")
    return net, xodr


def run_simulation(prefix: str, schedule: Schedule, window: VideoWindow) -> dict:
    net, xodr = network_paths(prefix)
    window.check_against(schedule)
    folder = runs.new_run_folder(prefix)
    info = {"network": prefix, "folder": str(folder), "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "schedule": {"vehicles per hour": schedule.vehicles_per_hour, "minutes": schedule.minutes,
                         "seed": schedule.seed},
            "video": {"start s": window.start_s, "seconds": window.seconds}, "ok": False, "seconds": {}}

    def save() -> None:
        (folder / "run.json").write_text(json.dumps(info, indent=1, ensure_ascii=False), encoding="utf-8")

    ui.emit_block("Simulation", [
        f"  {'Network':<16}: {prefix}",
        f"  {'Traffic':<16}: {schedule.describe()} (invented: random trips, not measured)",
        f"  {'Video':<16}: SUMO {window.start_s / 60:g} to {window.end_s / 60:g} min "
        f"({window.seconds:g} s), filmed in RoadRunner",
        f"  {'Saved in':<16}: {folder}",
    ])
    try:
        t0 = time.time()
        with ui.spinner("Making the traffic schedule (randomTrips, duarouter)"):
            demand = make_demand(net, str(folder), schedule)
        info["schedule"].update({"trips asked for": demand["requested"], "trips routed": demand["routed"]})
        info["seconds"]["schedule"] = round(time.time() - t0, 1)
        t0 = time.time()
        with ui.spinner(f"Running SUMO to {window.end_s / 60:g} min"):
            sumo = run_sumo(net, str(folder), schedule, window)
        info["sumo"] = sumo
        info["seconds"]["sumo"] = round(time.time() - t0, 1)
        ui.emit_block("SUMO", [
            f"  {'Trips':<24}: {demand['routed']} routed of {demand['requested']} asked for",
            f"  {'Vehicles in the video':<24}: {sumo['vehicles in the video']}, at most {sumo['most at once']} at once",
            f"  {'Traffic lights':<24}: {sumo['lights']}",
            f"  {'Teleports, collisions':<24}: {sumo.get('teleports')}, {sumo.get('collisions')}",
        ])
        with ui.spinner("Reading the SUMO record"):
            record = Record(net, str(folder / "fcd.xml"), str(folder / "tls_switch_states.xml"))
        t0 = time.time()
        video = film(prefix, net, xodr, record, window.start_s, window.seconds, folder,
                     runs.roadrunner_dir(prefix), step=ui.spinner)
        info["roadrunner"] = video
        info["seconds"]["roadrunner"] = round(time.time() - t0, 1)
        with ui.spinner("Writing the side-by-side page"):
            info["page"] = write_page(folder, record, window.start_s, window.seconds, video["views"],
                                      f"{prefix} - SUMO {window.start_s / 60:g}-{window.end_s / 60:g} min",
                                      video.get("step s"))
        info["ok"] = True
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        info["traceback"] = traceback.format_exc()[-3000:]
        if getattr(exc, "film", None):
            info["roadrunner"] = exc.film       # RoadRunner's part as far as it got
        raise
    finally:
        info["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
    views = info["roadrunner"]["views"]
    ui.emit_block("Saved", [
        f"  {'Folder':<14}: {folder}",
        f"  {'Page':<14}: view.html - SUMO on the left, RoadRunner on the right, one slider",
        f"  {'Videos':<14}: whole.mp4 ({views['whole']['bytes'] / 1e6:.1f} MB), "
        f"close.mp4 ({views['close']['bytes'] / 1e6:.1f} MB, junction {views['close']['junction']['junction']})",
        f"  {'SUMO':<14}: simulation.sumocfg runs the whole schedule; fcd.xml and tls_switch_states.xml are "
        "the record",
        f"  {'Took':<14}: " + ", ".join(f"{k} {v:g} s" for k, v in info["seconds"].items()),
    ])
    return info
