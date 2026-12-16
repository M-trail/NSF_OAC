"""
File: generation/network_fixes/lane_counts.py

Purpose:
- Step 0 of the network fixes (fix_for_3d): a road the OSM gives no lane count
  gets as many lanes as the OSM arrows of the road before it send straight on
  into it, written into the copy of the OSM.

Why:
- netconvert gives a road with no lanes tag its type's default - one lane a
  direction for a residential street - and then merges the lanes coming
  straight on into it inside the junction. On College Park the Capital Beltway
  exit marked "left|left;through|through|right|right" sends two lanes straight
  on into Ikea Way, which had one.

What:
- The lanes of a road whose last way has one turn:lanes entry per lane, marked
  through or unmarked (not merge_to_*), go straight on: to the road leaving
  most nearly straight on, within STRAIGHT_DEG, as in step 7.
- When that road has fewer lanes and the OSM gives it no lane count for its
  direction (no lanes, and on a two-way way no lanes:forward/backward), its
  ways get that many: lanes on a one-way way; lanes:forward or
  lanes:backward, the other direction's count and lanes on a two-way way.
- Measured on College Park: 6 roads, Ikea Way among them.
- The trip check afterwards puts back any road whose change moves a trip.
- A wider road lets netconvert apply the arrows of the roads into it, and it
  reads an unmarked lane as straight on only. A turn such a road had in the
  network as downloaded and so lost is given back (turns_taken, written with
  the step 7 connections) when one of its lanes is unmarked: the OSM forbids
  no turn from it, the rule of step 7. On College Park: Edgewood Road's left
  onto Rhode Island Avenue, Kenilworth Avenue's right onto Campus Drive.
"""

from __future__ import annotations

import math
import shutil
import xml.etree.ElementTree as ET
from collections import defaultdict

from .merges import ONE_WAY_TYPES, load, ways_of

STRAIGHT_DEG = 45.0
_STRAIGHT_ON = {"", "none", "through"}


def _straight_lanes(edge, tags) -> int:
    """How many lanes the edge's OSM arrows send straight on; 0 without one entry per lane."""
    n = len(edge.findall("lane"))
    back = edge.get("id").startswith("-")
    for w in reversed(ways_of(edge)):
        t = tags.get(w, {})
        spec = t.get("turn:lanes:backward" if back else "turn:lanes:forward") or (None if back else t.get("turn:lanes"))
        if spec is None:
            continue
        parts = spec.split("|")
        if len(parts) != n:
            return 0
        return sum(1 for part in parts if any(code.strip() in _STRAIGHT_ON for code in part.split(";")))
    return 0


def _one_way(t: dict) -> bool:
    return (t.get("oneway") in ("yes", "true", "1") or t.get("junction") == "roundabout"
            or (t.get("highway") in ONE_WAY_TYPES and t.get("oneway") != "no"))


def find_lane_counts(net_path: str, osm_path: str) -> list[dict]:
    """[{edge, name, junction, ways, lanes, now, backward, other, from}] for each road of net_path with fewer
    lanes than the arrows of a road before it send straight on into it, and no OSM lane count."""
    import numpy as np

    _, edges, outs, tags = load(net_path, osm_path)
    shape = {eid: np.array([tuple(map(float, p.split(",")[:2])) for p in e.find("lane").get("shape").split()])
             for eid, e in edges.items()}

    def heading(points, at_end):
        d = points[-1] - points[-2] if at_end else points[1] - points[0]
        return math.atan2(d[1], d[0])

    want = {}                                    # road -> (lanes, the road before it)
    for fid, f in edges.items():
        k = _straight_lanes(f, tags)
        if k < 2:
            continue
        a = heading(shape[fid], True)
        best = None
        for to in {c.get("to") for c in outs.get(fid, [])}:
            if to not in edges or "Added" in to:
                continue
            turn = abs(math.degrees((heading(shape[to], False) - a + math.pi) % (2 * math.pi) - math.pi))
            if turn <= STRAIGHT_DEG and (best is None or turn < best[0]):
                best = (turn, to)
        if best and k > want.get(best[1], (0, None))[0]:
            want[best[1]] = (k, fid)
    by_way = defaultdict(list)
    for eid, e in edges.items():
        for w in ways_of(e):
            by_way[w].append(eid)
    found = []
    for eid, (k, fid) in sorted(want.items()):
        e = edges[eid]
        back = eid.startswith("-")
        ws = ways_of(e)
        now = len(e.findall("lane"))
        if k <= now or any("lanes" in tags.get(w, {}) or ("lanes:backward" if back else "lanes:forward") in tags.get(w, {})
                           for w in ws):
            continue
        other = [x for w in ws for x in by_way[w] if x.startswith("-") != back]
        found.append({"edge": eid, "name": e.get("name") or "", "junction": e.get("from"), "ways": ws, "lanes": k,
                      "now": now, "backward": back, "from": fid,
                      "other": max((len(edges[x].findall("lane")) for x in other), default=0)})
    return found


def _cars(c) -> bool:
    return (c.get("allow") is None or "passenger" in c.get("allow")) and "passenger" not in (c.get("disallow") or "")


def turns_taken(before_path: str, after_path: str, osm_path: str,
                junctions: set[str]) -> dict[str, set[tuple[int, str, int]]]:
    """{road: {(from lane, to road, to lane)}} for each road into one of the junctions (of before_path) that had a
    turn there in before_path, the network as downloaded, and lost it in after_path, the network with the lane
    counts, while one of its lanes has no arrow: netconvert, now able to apply the road's arrows, reads an
    unmarked lane as straight on only, but the OSM forbids no turn from it (the rule of step 7)."""
    _, edges0, outs0, tags = load(before_path, osm_path)
    _, edges1, outs1, _ = load(after_path, osm_path)

    def unmarked(edge):
        back = edge.get("id").startswith("-")
        for w in reversed(ways_of(edge)):
            t = tags.get(w, {})
            spec = t.get("turn:lanes:backward" if back else "turn:lanes:forward") or (None if back else t.get("turn:lanes"))
            if spec is not None:
                return any(part.strip() in ("", "none") for part in spec.split("|"))
        return True

    taken = {}
    for fid, f in edges0.items():
        if f.get("to") not in junctions or fid not in edges1 or not unmarked(f):
            continue
        still = {c.get("to") for c in outs1.get(fid, []) if _cars(c)}
        gone = {(int(c.get("fromLane")), c.get("to"), int(c.get("toLane"))) for c in outs0.get(fid, [])
                if _cars(c) and c.get("to") in edges1 and c.get("to") not in still}
        if gone:
            taken[fid] = gone
    return taken


def give_back(net_path: str, osm_path: str, taken: dict[str, set[tuple[int, str, int]]]) -> dict[str, list[str]]:
    """{road: all its connection lines in net_path with its taken turns added} for each road whose turns can be
    given back: it and the roads and lanes of its turns are still there, and every connection of it is for cars
    (lines give no vehicle classes)."""
    _, edges, outs, _ = load(net_path, osm_path)
    lines = {}
    for fid, turns in taken.items():
        if fid not in edges or not all(_cars(c) for c in outs.get(fid, [])):
            continue
        n = len(edges[fid].findall("lane"))
        back = {(fl, to, tl) for fl, to, tl in turns if to in edges and fl < n and tl < len(edges[to].findall("lane"))}
        if back:
            now = {(int(c.get("fromLane")), c.get("to"), int(c.get("toLane"))) for c in outs.get(fid, [])}
            lines[fid] = [f'    <connection from="{fid}" to="{to}" fromLane="{fl}" toLane="{tl}"/>'
                          for fl, to, tl in sorted(now | back)]
    return lines


def write_lane_counts(osm_in: str, osm_out: str, cases: list[dict]) -> list[str]:
    """Write osm_in with each case's lane count on its ways to osm_out. Return a line per case."""
    if not cases:
        shutil.copyfile(osm_in, osm_out)
        return []
    tree = ET.parse(osm_in)
    ways = {w.get("id"): w for w in tree.getroot().findall("way")}
    counts = defaultdict(dict)                   # way -> {"forward"/"backward"/"one": lanes, "other": ...}
    for case in cases:
        for w in case["ways"]:
            if w not in ways:
                continue
            t = {x.get("k"): x.get("v") for x in ways[w].findall("tag")}
            if _one_way(t):
                counts[w]["one"] = case["lanes"]
            else:
                counts[w]["backward" if case["backward"] else "forward"] = case["lanes"]
                counts[w].setdefault("backward" if not case["backward"] else "forward", case["other"] or 1)

    def put(el, k, v):
        for x in el.findall("tag"):
            if x.get("k") == k:
                x.set("v", str(v))
                return
        ET.SubElement(el, "tag", {"k": k, "v": str(v)})

    for w, c in counts.items():
        if "one" in c:
            put(ways[w], "lanes", c["one"])
        else:
            put(ways[w], "lanes:forward", c["forward"])
            put(ways[w], "lanes:backward", c["backward"])
            put(ways[w], "lanes", c["forward"] + c["backward"])
    tree.write(osm_out, encoding="utf-8", xml_declaration=True)
    return [f"  {c['edge']} ({c['name'] or 'unnamed'}): {c['now']} -> {c['lanes']} lanes, from the arrows of {c['from']}"
            for c in cases]
