"""
File: generation/network_fixes/merges.py

Purpose:
- Step 8 of the network fixes (fix_for_3d): a lane that ends while its road
  goes on - nowhere to go, a square end in 3D - is sent where its neighbour
  goes, so the two merge. It needs no photo, only the OSM tags and the network
  netconvert made from them.

What:
- netconvert's choice of which lane ends is kept; only the merge is added. The
  neighbour whose direction matches the lane's own OSM arrow (turn:lanes) comes
  first, then one going straight, then the one on the right.
- A road ending in U-turns only is a road end, not a lane with nowhere to go.
- The connection file lists the road's existing connections with the merges,
  since netconvert drops the others of a road given only some. Measured on
  College Park: 63 lanes with nowhere to go before, none after.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import defaultdict

ONE_WAY_TYPES = {"motorway", "motorway_link"}       # one-way in OSM unless tagged otherwise


def load(net_path: str, osm_path: str):
    """(net root, {edge: element}, {edge: [its connections]}, {way: tags})."""
    net = ET.parse(net_path).getroot()
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    outs = defaultdict(list)
    for c in net.findall("connection"):
        if not c.get("from").startswith(":"):
            outs[c.get("from")].append(c)
    tags = {}
    for _, el in ET.iterparse(osm_path, events=("end",)):
        if el.tag == "way":
            tags[el.get("id")] = {t.get("k"): t.get("v") for t in el.findall("tag")}
            el.clear()
    return net, edges, outs, tags


def ways_of(edge) -> list[str]:
    """The OSM ways an edge was made from, in order."""
    ids = []
    for p in edge.iter("param"):
        if p.get("key") == "origId":
            ids += [w for w in p.get("value").split() if w not in ids]
    if not ids:
        m = re.match(r"^-?(\d+)", edge.get("id"))
        ids = [m.group(1)] if m else []
    return ids


def arrows(edge, tags) -> dict[int, set[str]]:
    """Each SUMO lane's arrow directions ('s', 'l', 'r', 't'), from the last way with turn:lanes."""
    n = len(edge.findall("lane"))
    back = edge.get("id").startswith("-")
    for w in reversed(ways_of(edge)):
        t = tags.get(w, {})
        spec = t.get("turn:lanes:backward" if back else "turn:lanes:forward") or (None if back else t.get("turn:lanes"))
        if spec is None:
            continue
        parts = spec.split("|")
        if len(parts) != n:
            return {}
        out = {}
        for p, part in enumerate(parts):          # OSM lists lanes left to right
            dirs = set()
            for code in part.split(";"):
                code = code.strip()
                if "left" in code and "merge" not in code:
                    dirs.add("l")
                elif "right" in code and "merge" not in code:
                    dirs.add("r")
                elif code == "reverse":
                    dirs.add("t")
                else:
                    dirs.add("s")
            out[n - 1 - p] = dirs
        return out
    return {}


def family(sumo_dir: str) -> str:
    return {"L": "l", "R": "r"}.get(sumo_dir, sumo_dir)


def dead_lanes(edges, outs) -> dict[str, list[int]]:
    """{edge: [lane index]} for lanes with no way on while their road goes on (not by a U-turn only)."""
    found = {}
    for eid, e in edges.items():
        cs = outs.get(eid, [])
        if not cs or all(c.get("dir") == "t" for c in cs):
            continue
        used = {int(c.get("fromLane")) for c in cs}
        dead = [i for i in range(len(e.findall("lane"))) if i not in used]
        if dead:
            found[eid] = dead
    return found


def merge_dead_lanes(net_path: str, osm_path: str, con_out: str) -> list[str]:
    """Write con_out with a merge for every lane of net_path that has nowhere to go. Return report lines."""
    _, edges, outs, tags = load(net_path, osm_path)
    lines, merges = [], 0
    dead_by_edge = dead_lanes(edges, outs)
    for eid, dead in sorted(dead_by_edge.items()):
        arr = arrows(edges[eid], tags)
        go = defaultdict(list)                  # lane -> [(to, toLane, dir)]
        for c in outs[eid]:
            go[int(c.get("fromLane"))].append((c.get("to"), int(c.get("toLane")), family(c.get("dir"))))
        added = []
        todo = list(dead)
        while todo:
            progress = False
            for i in list(todo):
                options = []
                for side, j in ((0, i - 1), (1, i + 1)):        # right neighbour first on a tie
                    for to, tl, d in go.get(j, ()):
                        score = (d in arr.get(i, ()), d == "s", -side)
                        options.append((score, to, tl, d))
                if options:
                    _, to, tl, d = max(options)
                    go[i].append((to, tl, d))
                    added.append((i, to, tl))
                    todo.remove(i)
                    progress = True
            if not progress:
                break
        merges += len(added)
        for c in outs[eid]:
            lines.append(f'    <connection from="{eid}" to="{c.get("to")}" fromLane="{c.get("fromLane")}" toLane="{c.get("toLane")}"/>')
        for i, to, tl in added:
            lines.append(f'    <connection from="{eid}" to="{to}" fromLane="{i}" toLane="{tl}"/>')
    with open(con_out, "w", encoding="utf-8") as f:
        f.write("<connections>\n" + "\n".join(lines) + "\n</connections>\n")
    return [f"  Lanes with nowhere to go merged into a neighbour: {merges}, on {len(dead_by_edge)} roads"]
