"""
File: simulation/runs.py

Purpose:
- Where simulation runs go, and which networks can be run.
- A run is a folder simulations/<network prefix>/<YYMMDD_HHMMSS>/ beside
  output/, not in it: output/ keeps only a build's three files. What RoadRunner needs again for the same network (the scenario,
  its pool cars) is kept in simulations/<network prefix>/roadrunner/.
- The networks offered are the builds in output/ with both a .net.xml and an
  .xodr. Whether RoadRunner can simulate one is judged from the .xodr's size:
  the map RoadRunner sends its simulator must be under 26,214,400 bytes (a
  limit compiled into RoadRunner), and that map came to 0.71 times the .xodr
  both times it was measured (Hyattsville 37.4 MB -> 26.6 MB, 1.4 % over;
  Riverdale Park 21.7 MB -> 15.5 MB).
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from ..shared.paths import get_default_out_dir, get_project_root

MAP_LIMIT_BYTES = 26_214_400
MAP_PER_XODR = 0.71
FILE_LABELS = {
    "view.html": "side-by-side page: SUMO left, RoadRunner right, one slider",
    "whole.mp4": "RoadRunner video: the whole network",
    "close.mp4": "RoadRunner video: the busiest junction",
    "simulation.sumocfg": "SUMO run of the whole schedule (SUMO or SUMO GUI)",
    "routes.rou.xml": "the schedule's routes",
    "trips.trips.xml": "the schedule's trips",
    "fcd.xml": "SUMO record: every vehicle every 0.1 s in the video's window",
    "tls_switch_states.xml": "SUMO record: every traffic light's changes",
    "stats.xml": "SUMO statistics",
    "run.json": "what was asked for and what came out",
}
MAIN_FILES = ("view.html", "whole.mp4", "close.mp4", "simulation.sumocfg")


def sim_dir() -> Path:
    path = Path(get_project_root()) / "simulations"
    path.mkdir(parents=True, exist_ok=True)
    return path


def roadrunner_dir(prefix: str) -> Path:
    return sim_dir() / prefix / "roadrunner"


def new_run_folder(prefix: str) -> Path:
    base = sim_dir() / prefix
    stamp = time.strftime("%y%m%d_%H%M%S")
    folder = base / stamp
    n = 1
    while folder.exists():
        n += 1
        folder = base / f"{stamp}_{n}"
    folder.mkdir(parents=True)
    return folder


def _built_at(prefix: str) -> str:
    match = re.search(r"_(\d{10})$", prefix)
    if not match:
        return ""
    try:
        return datetime.strptime(match.group(1), "%y%m%d%H%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def networks() -> list[dict]:
    """The builds in output/ that have a network and an .xodr, newest first."""
    out_dir = Path(get_default_out_dir())
    rows = []
    for net in out_dir.glob("*.net.xml"):
        prefix = net.name[: -len(".net.xml")]
        if prefix.endswith(".unfixed"):
            continue
        xodr = out_dir / f"{prefix}.xodr"
        if not xodr.is_file():
            continue
        xodr_bytes = xodr.stat().st_size
        map_bytes = xodr_bytes * MAP_PER_XODR
        rows.append({
            "prefix": prefix,
            "built": _built_at(prefix),
            "mtime": net.stat().st_mtime,
            "net_mb": round(net.stat().st_size / 1e6, 1),
            "xodr_mb": round(xodr_bytes / 1e6, 1),
            "map_mb_estimate": round(map_bytes / 1e6, 1),
            # 95 % of the limit: the 0.71 was measured twice, not proven
            "fits_roadrunner": map_bytes < 0.95 * MAP_LIMIT_BYTES,
        })
    rows.sort(key=lambda row: row["mtime"], reverse=True)
    return rows


def run_files(folder: Path) -> list[dict]:
    root = sim_dir()
    files = []
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        files.append({"name": path.name, "size": path.stat().st_size, "url": "/simulations/" + rel,
                      "label": FILE_LABELS.get(path.name, ""), "main": path.name in MAIN_FILES})
    files.sort(key=lambda f: (not f["main"], MAIN_FILES.index(f["name"]) if f["main"] else 0, f["name"]))
    return files


def last_run() -> dict | None:
    """The newest run folder with a run.json: its summary and files."""
    best = None
    root = sim_dir()
    for summary in root.glob("*/*/run.json"):
        when = summary.stat().st_mtime
        if best is None or when > best[0]:
            best = (when, summary)
    if best is None:
        return None
    folder = best[1].parent
    try:
        info = json.loads(best[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    return {"folder": str(folder), "network": info.get("network", folder.parent.name),
            "finished": info.get("finished", ""), "ok": bool(info.get("ok")), "error": info.get("error", ""),
            "files": run_files(folder)}


def resolve(rel: str) -> Path | None:
    """A file under simulations/ named by its path relative to it, or None when it is not one."""
    root = sim_dir().resolve()
    try:
        path = (root / rel).resolve()
    except (OSError, ValueError):
        return None
    if root not in path.parents or not path.is_file():
        return None
    return path


__all__ = ["networks", "new_run_folder", "roadrunner_dir", "run_files", "last_run", "resolve", "sim_dir",
           "MAP_LIMIT_BYTES", "MAP_PER_XODR"]
