"""
File: simulation/page.py

Purpose:
- The side-by-side page of a run: SUMO's record drawn in 2D on the left (lanes,
  vehicles coloured by speed, a bar per controlled lane in its light's colour),
  RoadRunner's video on the right, one slider. The video is the clock: at its
  second t the left side draws SUMO's second START + t, which is how the video
  was made.
- view.html (from the template beside this file) and view_data.js go into the
  run folder next to whole.mp4 and close.mp4. The page needs no server: it can
  be opened from the folder in Chrome or Edge; the web UI serves the same folder.

Main Functions:
- write_page(folder, record, start_s, seconds, views): the two files.
"""

from __future__ import annotations

import json
from pathlib import Path

from .record import Record

STEP_S = 0.1
TEMPLATE = Path(__file__).resolve().parent / "view.html"


def page_data(record: Record, start_s: float, seconds: float, views: dict, title: str,
              rr_step_s: float | None = None) -> dict:
    n = int(round(seconds / STEP_S))
    ids: dict[str, int] = {}
    frames, lights = [], []
    for k in range(n + 1):
        t = start_s + k * STEP_S
        row = []
        for car, (x, y, _, yaw, _, speed) in sorted(record.cars_at(t).items()):
            row.append([ids.setdefault(car, len(ids)), round(x, 2), round(y, 2), round(yaw, 3), round(speed, 1)])
        frames.append(row)
        lights.append("".join(record.lights_at(t)))
    changes = [[0, lights[0]]] + [[k, s] for k, s in enumerate(lights) if k and s != lights[k - 1]]
    videos = []
    for name, view in views.items():
        junction = view.get("junction") or {}
        videos.append({
            "file": view["file"],
            "label": "whole network" if name == "whole" else f"busiest junction ({junction.get('junction', '?')})",
            "focus": None if name == "whole" else [junction.get("x"), junction.get("y")],
        })
    return {"title": title, "start": start_s, "dur": seconds, "step": STEP_S, "rr_step": rr_step_s,
            "bounds": record.bounds, "lanes": record.lanes, "bars": [bar["p"] for bar in record.bars],
            "videos": videos, "frames": frames, "lights": changes, "vehicles": len(ids)}


def write_page(folder: Path, record: Record, start_s: float, seconds: float, views: dict, title: str,
               rr_step_s: float | None = None) -> dict:
    data = page_data(record, start_s, seconds, views, title, rr_step_s)
    (folder / "view_data.js").write_text("window.TWIN = " + json.dumps(data, separators=(",", ":")) + ";\n",
                                         encoding="utf-8")
    (folder / "view.html").write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    return {"page": "view.html", "data": "view_data.js", "frames": len(data["frames"]),
            "vehicles": data["vehicles"], "light changes": len(data["lights"])}
