"""
File: generation/network_fixes/carriageways.py

Purpose:
- Step 4 of the network fixes (fix_for_3d): the two carriageways of a street
  drawn closer than their lanes are wide where they split are pushed apart,
  in a copy of the OSM.

Which pairs:
- At a node where one one-way way of a street ends and another one-way way of
  the same street (same name) starts, running back alongside it (within
  MAX_TURN_DEG), the two are its two carriageways. Their lanes lie on each
  other when their lines are closer than half their widths together: 1.6 m a
  lane, the lanes counted in the network. When a node of either within NEAR_M
  of the split is that close to the other, the pair is pushed apart to half
  their widths plus CLEAR_M.
- Measured on College Park's major roads: Stadium Drive (2.1 m apart, pushed
  to 5.3 m) and Stream Bank Lane (2.2 m, to 3.7 m).

The push:
- Every node of either way within NEAR_M of the split, used by that way alone
  and other than the split itself, is moved away from the other way's line by
  half of what is missing, ROUNDS times.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict

HALF_LANE_M, CLEAR_M, NEAR_M, MAX_TURN_DEG, ROUNDS = 1.6, 0.5, 40.0, 30.0, 4
LINKS = {"motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link"}


def find_pairs(osm_path: str, net_path: str) -> list[dict]:
    """[{case: "way:way:metres", name, gap}] for every street whose carriageways lie on each other at a split."""
    import numpy as np
    import pyproj
    import shapely

    net = ET.parse(net_path).getroot()
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    edge_ways = {}
    for eid in edges:
        ws = [w for p in edges[eid].iter("param") if p.get("key") == "origId" for w in p.get("value").split()]
        m = re.match(r"^-?(\d+)", eid)
        edge_ways[eid] = ws or ([m.group(1)] if m else [])
    osm = ET.parse(osm_path).getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways, tags = {}, {}
    for w in osm.findall("way"):
        t = {x.get("k"): x.get("v") for x in w.findall("tag")}
        if "highway" in t and t["highway"] not in LINKS:
            ways[w.get("id")] = [nd.get("ref") for nd in w.findall("nd") if nd.get("ref") in nodes]
            tags[w.get("id")] = t

    def xy(n):
        x, y = proj(float(nodes[n].get("lon")), float(nodes[n].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def one_way(t):
        return t.get("oneway") in ("yes", "true", "1") or (t.get("highway") == "motorway" and t.get("oneway") != "no")

    def lanes(wid):
        return max((len(e.findall("lane")) for eid, e in edges.items() if wid in edge_ways[eid]), default=0)

    ending, starting = defaultdict(list), defaultdict(list)
    for wid, r in ways.items():
        if len(r) >= 2 and one_way(tags[wid]) and tags[wid].get("name"):
            ending[r[-1]].append(wid)
            starting[r[0]].append(wid)
    pairs = []
    for n in sorted(set(ending) & set(starting)):
        for a in ending[n]:
            for b in starting[n]:
                if a == b or tags[a]["name"] != tags[b]["name"]:
                    continue
                ra, rb = ways[a], ways[b]
                da = xy(ra[-2]) - xy(n)                  # from the split back along a
                db = xy(rb[1]) - xy(n)                   # from the split on along b
                turn = math.degrees(abs((math.atan2(da[1], da[0]) - math.atan2(db[1], db[0]) + math.pi)
                                        % (2 * math.pi) - math.pi))
                if turn > MAX_TURN_DEG:
                    continue
                need = HALF_LANE_M * (max(lanes(a), 1) + max(lanes(b), 1)) + CLEAR_M
                la, lb = shapely.linestrings([xy(m) for m in ra]), shapely.linestrings([xy(m) for m in rb])
                gaps = [float(shapely.distance(lb, shapely.points(*xy(m)))) for m in ra[:-1]
                        if np.linalg.norm(xy(m) - xy(n)) <= NEAR_M]
                gaps += [float(shapely.distance(la, shapely.points(*xy(m)))) for m in rb[1:]
                         if np.linalg.norm(xy(m) - xy(n)) <= NEAR_M]
                if gaps and min(gaps) < need - CLEAR_M:          # their lanes really lie on each other
                    pairs.append({"case": f"{a}:{b}:{need:.1f}", "name": tags[a]["name"], "gap": round(min(gaps), 1)})
    return pairs


def separate(osm_in: str, net_path: str, osm_out: str, cases: list[str]) -> list[str]:
    """Push each case's two ways apart in a copy of osm_in written to osm_out. Return a line per case."""
    import numpy as np
    import pyproj
    import shapely

    loc = ET.parse(net_path).getroot().find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    tree = ET.parse(osm_in)
    osm = tree.getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways = {w.get("id"): w for w in osm.findall("way")}
    users = {}
    for w, el in ways.items():
        for nd in el.findall("nd"):
            users.setdefault(nd.get("ref"), set()).add(w)

    def get(nid):
        x, y = proj(float(nodes[nid].get("lon")), float(nodes[nid].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def put(nid, p):
        lon, lat = proj(p[0] - off[0], p[1] - off[1], inverse=True)
        nodes[nid].set("lon", f"{lon:.7f}")
        nodes[nid].set("lat", f"{lat:.7f}")

    def refs(w):
        return [nd.get("ref") for nd in ways[w].findall("nd")]

    lines = []
    for case in cases:
        a, b, need = case.split(":")
        need = float(need)
        shared = set(refs(a)) & set(refs(b))
        if not shared:
            lines.append(f"  {a} and {b} share no node; left as they are")
            continue
        s = shared.pop()
        centre = get(s)
        movable = {w: [n for n in refs(w) if n != s and math.dist(get(n), centre) <= NEAR_M
                       and users.get(n) == {w}] for w in (a, b)}
        if not movable[a] and not movable[b]:
            lines.append(f"  {a} / {b} at node {s}: no node of either is free to move; left as they are")
            continue
        before = min((shapely.distance(shapely.linestrings([get(m) for m in refs(b)]), shapely.points(get(n)))
                      for n in movable[a]), default=float("nan"))
        for _ in range(ROUNDS):
            for w, other in ((a, b), (b, a)):
                other_line = shapely.linestrings([get(n) for n in refs(other)])
                for n in movable[w]:
                    p = get(n)
                    q = np.array(shapely.line_interpolate_point(
                        other_line, shapely.line_locate_point(other_line, shapely.points(p))).coords[0])
                    gap = float(np.hypot(*(p - q)))
                    if gap < need:
                        away = (p - q) / gap if gap > 1e-6 else np.array([0.0, 1.0])
                        put(n, p + away * (need - gap) / 2)
        gaps = [shapely.distance(shapely.linestrings([get(m) for m in refs(b)]), shapely.points(get(n))) for n in movable[a]]
        lines.append(f"  {a} / {b} at node {s}: moved {len(movable[a])} + {len(movable[b])} nodes; "
                     f"nearest node {before:.1f} m -> {min(gaps, default=float('nan')):.1f} m from the other (needs {need})")
    tree.write(osm_out, encoding="utf-8", xml_declaration=True)
    return lines
