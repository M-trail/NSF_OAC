"""
File: generation/network_fixes/overlaps.py

Purpose:
- Where lanes of a SUMO network lie on each other, sorted by kind: the survey
  the link moves (step 1) and the junction joins (step 2) pick their places
  from, and that tells how far the fixes got.

What:
- Each lane is its shape widened to its width, with flat ends. Pairs meant to
  touch are left out: lanes of one edge, the two directions of one street
  where they only meet at the centre line, a lane and the junction path it
  leads into or comes out of, and paths of one junction (which cross by
  design). What is left over 0.05 m2 is one row:
  - merge / diverge: lanes of two roads that end (start) at one junction, side by side
  - roads side by side: other pairs of roads within SIDE_DEG of each other
  - roads crossing: two roads crossing at more than SIDE_DEG
  - path on a road: a junction path lying on a road it does not lead into or come from
  - paths of two junctions: paths of neighbouring junctions on each other
  - separated in height: lanes CLEAR_M apart in height where they cross in plan
"""

from __future__ import annotations

import collections
import math
import xml.etree.ElementTree as ET

KINDS = ["merge", "diverge", "roads side by side", "two directions of one street", "roads crossing",
         "path on a road", "paths of two junctions", "separated in height"]
MIN_AREA_M2 = 1.0
SIDE_DEG = 30.0
CLEAR_M = 4.0           # lanes this far apart in height where they overlap in plan do not touch


def survey(net_path: str) -> list[dict]:
    """[{kind, lane_a, lane_b, area_m2, angle_deg}] for every pair of lanes lying on each
    other, largest first within each kind, kinds in KINDS order."""
    import numpy as np
    import shapely
    from shapely.strtree import STRtree

    net = ET.parse(net_path).getroot()
    lanes, node_ends = [], {}
    for e in net.findall("edge"):
        internal = e.get("function") == "internal"
        if not internal:
            node_ends[e.get("id")] = (e.get("from"), e.get("to"))
        junction = e.get("id")[1:].rsplit("_", 1)[0] if internal else None
        for lane in e.findall("lane"):
            raw = [[float(v) for v in p.split(",")] for p in lane.get("shape").split()]
            pts = np.array([p[:2] for p in raw])
            zs = np.array([p[2] if len(p) > 2 else 0.0 for p in raw])
            line = shapely.linestrings(pts)
            width = float(lane.get("width", 3.2))
            lanes.append(dict(id=lane.get("id"), edge=e.get("id"), internal=internal, junction=junction, line=line,
                              cum=np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]), z=zs,
                              poly=shapely.buffer(line, width / 2, cap_style="flat", join_style="mitre",
                                                  mitre_limit=3.0)))
    linked = set()
    for c in net.findall("connection"):
        from_lane = f"{c.get('from')}_{c.get('fromLane')}"
        to_lane = f"{c.get('to')}_{c.get('toLane')}"
        if c.get("via"):
            linked.add(frozenset((from_lane, c.get("via"))))
            linked.add(frozenset((c.get("via"), to_lane)))
        linked.add(frozenset((from_lane, to_lane)))

    def street(edge):
        return edge.lstrip("-").split("#")[0]

    def heading(line, point):
        d = shapely.line_locate_point(line, point)
        a = shapely.line_interpolate_point(line, max(d - 1.0, 0.0))
        b = shapely.line_interpolate_point(line, min(d + 1.0, line.length))
        return math.atan2(b.y - a.y, b.x - a.x)

    polys = [lane["poly"] for lane in lanes]
    tree = STRtree(polys)
    rows = []
    for i, j in zip(*tree.query(polys, predicate="intersects")):
        if i >= j:
            continue
        a, b = lanes[i], lanes[j]
        if a["edge"] == b["edge"] or frozenset((a["id"], b["id"])) in linked:
            continue
        if a["internal"] and b["internal"] and a["junction"] == b["junction"]:
            continue
        area = shapely.area(shapely.intersection(a["poly"], b["poly"]))
        if area < 0.05:
            continue
        if not a["internal"] and not b["internal"] and street(a["edge"]) == street(b["edge"]) and area < MIN_AREA_M2:
            continue
        centre = shapely.centroid(shapely.intersection(a["poly"], b["poly"]))
        angle = abs((heading(a["line"], centre) - heading(b["line"], centre) + math.pi) % (2 * math.pi) - math.pi)
        angle = math.degrees(min(angle, math.pi - angle))      # side by side either way round
        dz = abs(float(np.interp(shapely.line_locate_point(a["line"], centre), a["cum"], a["z"]))
                 - float(np.interp(shapely.line_locate_point(b["line"], centre), b["cum"], b["z"])))
        if dz >= CLEAR_M:
            kind = "separated in height"
        elif a["internal"] and b["internal"]:
            kind = "paths of two junctions"
        elif a["internal"] or b["internal"]:
            kind = "path on a road"
        else:
            ea, eb = node_ends[a["edge"]], node_ends[b["edge"]]
            if angle >= SIDE_DEG:
                kind = "roads crossing"
            elif ea[1] == eb[1]:
                kind = "merge"
            elif ea[0] == eb[0]:
                kind = "diverge"
            elif street(a["edge"]) == street(b["edge"]):
                kind = "two directions of one street"
            else:
                kind = "roads side by side"
        rows.append({"kind": kind, "lane_a": a["id"], "lane_b": b["id"], "area_m2": round(float(area), 2),
                     "angle_deg": round(angle)})
    rows.sort(key=lambda r: (KINDS.index(r["kind"]), -r["area_m2"]))
    return rows


def touching_m2(rows: list[dict]) -> tuple[int, float]:
    """(pairs of edges, m2) lying on each other by more than MIN_AREA_M2 and touching in 3D:
    not separated in height, and not the two directions of one street."""
    found = collections.defaultdict(float)
    for r in rows:
        if r["kind"] in ("separated in height", "two directions of one street"):
            continue
        key = tuple(sorted((r["lane_a"].rsplit("_", 1)[0], r["lane_b"].rsplit("_", 1)[0])))
        found[key] += r["area_m2"]
    pairs = {k: v for k, v in found.items() if v >= MIN_AREA_M2}
    return len(pairs), sum(pairs.values())
