"""
File: generation/network_fixes/ramp_merge.py

Purpose:
- Step 3 of the network fixes (fix_for_3d): a ramp whose lanes lie on the road
  it joins, before OSM joins the two, is made to join where they actually come
  together - and a ramp leaving a road is made to leave where they actually
  part. The build is converted again from a copy of the OSM with those points
  moved.
- This was the fix_ramp_merges characteristic until 2026-10-22, then retired
  for an .xodr-only version; it is back unchanged, now that fixes go into the
  SUMO network and the .xodr is written from it.

Why:
- OSM draws a ramp as a line of its own, often closer to the main road than
  their lanes are wide, and netconvert gives each road its full width around
  its own line. Where they run side by side the lanes lie on each other. SUMO
  does not mind; the .xodr has both, and RoadRunner draws one road through
  the other. On College Park's major roads 26 merges and diverges
  overlapped, 3,094 m2 in all: the ramp that is OpenDRIVE road 16942 lay on
  University Boulevard East for its last 114 m.
- Measured there: 23 of the 26 moved, the overlap fell to 65 m2, and every
  trip of up to 1 km near a moved point was still possible and none was new.
- netconvert itself hides a side-by-side stretch of up to about 100 m inside
  the junction, so no ordinary lane shows it. Stretched that far, the junction
  draws each path through it as its own curve, and they run into each other:
  the slip lane from University Boulevard East to Stadium Drive (OpenDRIVE road
  18744) lay 80 m2 on the straight paths of a 55 m junction. A junction of at
  least 30 m whose paths do that is moved too; there it fell to 3 m2.
- A moved point leaves the road between it and the old point with the main
  road's lanes. Where that is fewer than beyond the old point - on the Capital
  Beltway, 6 lanes down to 4 for 33 m before a diverge and for 40 m after a
  merge - the move is made again with that road keeping its lanes.
"""

from __future__ import annotations

import heapq
import math
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

from ...shared import ui
from ..netconvert import run_netconvert
from ..progress import print_ui, spinner

# Lanes this close in direction run side by side; further apart, they cross.
SIDE_BY_SIDE_DEG = 25.0
# An overlap shorter than this is left alone: the junction covers most of it.
MIN_OVERLAP_M = 10.0
# A merge or diverge whose paths run into each other inside a junction at least
# this long is moved too, although no ordinary lanes overlap there. On College
# Park's major roads one junction was (54 m); the next longest was 28 m.
LONG_JUNCTION_M = 30.0
# netconvert's lane width when OSM gives none, as in every build here.
LANE_WIDTH_M = 3.2
# The ramp's new last stretch, from where the overlap starts (P) to where it
# now meets the road (Q), is 1.5 times the sideways gap at P, 10 to 30 m: it
# joins at a slant, like a ramp, rather than square, like a side street. At 3
# times the slant was so shallow that netconvert's junction at Q stayed a thin
# strip, and on a wide road the ramp's end still lay on the outer lane before
# reaching it: 22 m2 on the Capital Beltway (road 16898). At 1.5 the junction
# grows over that stretch. Measured on College Park's major roads, the overlap
# left apart from one diverge on the edge of the area: 3x 99 m2, 2x 84,
# 1.5x 66, 1x 63.
CONNECTOR_PER_GAP = 1.5
CONNECTOR_MIN_M, CONNECTOR_MAX_M = 10.0, 30.0
# Q stays at least this far short of the point where OSM joined them.
ROOM_M = 5.0
# How far from P the main road's OSM way is looked for.
MAIN_WAY_SEARCH_M = 15.0
# The trip check, between edges the move left exactly as they were within
# NEAR_M of a moved point: a trip of up to TRIP_M in one network must exist
# within TRIP_SLACK_M in the other, since a moved merge makes a trip a little
# longer or shorter.
NEAR_M, TRIP_M, TRIP_SLACK_M = 600.0, 1000.0, 1500.0
# A moved point that changes a trip is put back and the copy converted again.
# After this many rounds the build is left as OSM had it.
MAX_ROUNDS = 3
# Ids for the nodes the copy adds. OSM's own were about 1.3e10 in 2026.
NEW_NODE_ID = 900_000_000_000

_WAY_ID = re.compile(r"^-?(\d+)")
_TITLE = "Ramp merges"


def ramp_fix_osm_path(osm_path: str) -> str:
    """<prefix>.rampfix.osm.xml beside <prefix>.osm.xml: the copy that is converted."""
    stem = (osm_path[: -len(".osm.xml")] if osm_path.endswith(".osm.xml")
            else os.path.splitext(osm_path)[0])
    return f"{stem}.rampfix.osm.xml"


def fix_ramp_merges(osm_path: str, net_path: str, netconvert: str,
                    netconvert_options: list[str] | None,
                    extra_flags: list[str] | None = None) -> list[dict]:
    """Convert the build again with ramps joining the road where their lanes meet it.

    The first conversion is the reference. Its merges and diverges are
    measured, the points are moved in a copy of the OSM, and the copy is
    converted with exactly the same options and flags, so the .netccfg written
    last names the copy and still reproduces the delivered network. A move
    that changes which edge can be reached from which is put back. When
    nothing needs moving, or no set of moves leaves every trip as it was, the
    first conversion stands. Like the .xodr, this never stops a build.
    Returns the moves made.
    """
    try:
        import pyproj  # noqa: F401
        import shapely  # noqa: F401
    except ImportError:
        ui.notice("fix_ramp_merges needs shapely and pyproj, which are not installed. "
                  "The network was built without it.")
        return []
    state = {"patched": False}
    try:
        return _fix(osm_path, net_path, netconvert, netconvert_options, extra_flags, state)
    except Exception as exc:
        ui.notice(f"fix_ramp_merges stopped: {exc}. The network is the one converted from the OSM as downloaded.")
        if state["patched"]:
            run_netconvert(osm_path, net_path, netconvert, netconvert_options, extra_flags=extra_flags)
        return []


def _fix(osm_path, net_path, netconvert, netconvert_options, extra_flags, state):
    with spinner("  - Looking for ramps lying on the road they join"):
        before = _load_net(net_path)
        if before["location"].get("projParameter", "!") in ("", "!"):
            print_ui(_TITLE, ["  The network has no map projection, so its ramps cannot be traced in the OSM."])
            return []
        pairs = _merge_diverge_overlaps(before)
        # Overlaps netconvert has already put inside a junction: no ordinary
        # lane shows them, but the paths through the junction lie on each other.
        hidden = {key: value for key, value in _long_junction_pairs(before).items() if key not in pairs}
        pairs.update(hidden)
    if not pairs:
        print_ui(_TITLE, ["  No ramp's lanes lie on the road it joins or leaves; nothing was moved."])
        return []

    patched = ramp_fix_osm_path(osm_path)
    keep: set[str] = set()
    keep_lanes: set[str] = set()
    skipped: list[tuple[str, str]] = []
    # One round more than the put-backs need, for moving again where a gap in
    # the lanes showed.
    for _ in range(MAX_ROUNDS + 1):
        osm = _Osm(osm_path, before["location"])
        plans, skipped = _plan(before, pairs, osm, keep, set(hidden), keep_lanes)
        if not plans:
            break
        osm.write(patched)
        state["patched"] = True
        run_netconvert(patched, net_path, netconvert, netconvert_options, extra_flags=extra_flags)
        with spinner("  - Checking that every trip near a moved ramp is unchanged"):
            after = _load_net(net_path)
            changed = _changed_trips(before, after, plans)
            gaps = set() if changed else _lane_gaps(after, plans) - keep_lanes
        if gaps:
            keep_lanes |= gaps
            continue
        if not changed:
            _report(before, pairs, after, plans, skipped, patched, set(hidden))
            return plans
        keep |= changed

    # Nothing could be moved, or every attempt changed some trip.
    if state["patched"]:
        run_netconvert(osm_path, net_path, netconvert, netconvert_options, extra_flags=extra_flags)
        state["patched"] = False
        os.remove(patched)
    why = ("none could be moved without changing where traffic can go" if keep
           else "none of them is a merge or diverge this rule moves")
    lines = [f"  {len(pairs)} merge(s) or diverge(s) have lanes lying on each other, but {why},",
             "  so the network is as OSM has it."]
    print_ui(_TITLE, lines + _skip_lines(skipped))
    return []


def _report(before, pairs, after, plans, skipped, patched, hidden=frozenset()):
    area_before = sum(area for key, (_, area) in pairs.items() if key not in hidden)
    area_after = sum(area for _, area in _merge_diverge_overlaps(after).values())
    merges = sum(p["kind"] == "merge" for p in plans)
    in_junction = sum(p["long_junction"] for p in plans)
    kept = sum(p["kept_lanes"] for p in plans)
    lines = [
        f"  {len(plans)} ramp(s) now join or leave the road where their lanes meet it"
        f" ({merges} merge(s), {len(plans) - merges} diverge(s)).",
        f"  Lanes lying on each other at merges and diverges: {area_before:,.0f} m2 -> {area_after:,.0f} m2.",
    ]
    if in_junction:
        lines.append(f"  {in_junction} of them had paths lying on each other inside a junction"
                     " netconvert had stretched over the overlap.")
    if kept:
        lines.append(f"  At {kept}, the road between the new point and the old one keeps the lanes"
                     " it had, rather than the main road's fewer.")
    lines += [
        "  Checked: every trip of up to 1 km near a moved point is still possible, and none is new.",
        f"  Converted from {os.path.basename(patched)}, a copy of the OSM with those points",
        "  moved; the .netccfg names it, so it reproduces this network.",
    ]
    print_ui(_TITLE, lines + _skip_lines(skipped))


def _skip_lines(skipped):
    if not skipped:
        return []
    reasons = Counter(why for _, why in skipped)
    return [f"  Left as OSM has them: {len(skipped)} - "
            + "; ".join(f"{count} {why}" for why, count in reasons.most_common()) + "."]


# =========================
# READING
# =========================

def _shape(text):
    return [tuple(map(float, point.split(",")[:2])) for point in (text or "").split()]


def _load_net(path):
    """Edges, lanes as areas, the connections between edges, and junction types."""
    from shapely.geometry import LineString
    from shapely.strtree import STRtree

    root = ET.parse(path).getroot()
    net = {"edges": {}, "lanes": [], "junctions": {}, "next": defaultdict(set),
           "inner": {}, "through": [], "location": dict(root.find("location").attrib)}
    for junction in root.iter("junction"):
        if junction.get("type") != "internal":
            net["junctions"][junction.get("id")] = (junction.get("type"), float(junction.get("x")),
                                                    float(junction.get("y")))
    for edge in root.iter("edge"):
        if edge.get("function") == "internal":
            # The paths through junctions, for the long junctions below.
            for lane in edge.findall("lane"):
                net["inner"][lane.get("id")] = (LineString(_shape(lane.get("shape"))),
                                                float(lane.get("width", LANE_WIDTH_M)))
            continue
        eid, lanes = edge.get("id"), edge.findall("lane")
        match = _WAY_ID.match(eid)
        lines = [LineString(_shape(lane.get("shape"))) for lane in lanes]
        net["edges"][eid] = {
            "src": edge.get("from"), "dst": edge.get("to"), "type": edge.get("type") or "",
            "way": match.group(1) if match else None, "rev": eid.startswith("-"),
            "shapes": tuple(lane.get("shape") for lane in lanes),
            "length": float(lanes[0].get("length")), "line": lines[0], "lanes": len(lanes),
        }
        for lane, line in zip(lanes, lines):
            # Flat ends, as the .xodr has them; the junction covers the rest.
            net["lanes"].append({"edge": eid, "line": line,
                                 "poly": line.buffer(float(lane.get("width", 3.2)) / 2, cap_style=2, join_style=2)})
    for connection in root.iter("connection"):
        source, target = connection.get("from"), connection.get("to")
        if source in net["edges"] and target in net["edges"]:
            net["next"][source].add(target)
            if connection.get("via"):
                net["through"].append((source, int(connection.get("fromLane")), target,
                                       int(connection.get("toLane")), connection.get("via")))
    net["tree"] = STRtree([lane["poly"] for lane in net["lanes"]])
    return net


def _heading(line, point):
    at = line.project(point)
    a, b = line.interpolate(max(at - 1, 0)), line.interpolate(min(at + 1, line.length))
    return math.atan2(b.y - a.y, b.x - a.x)


def _angle(line_a, line_b, point):
    """Degrees between two lines' directions at point, 0-180."""
    turn = _heading(line_b, point) - _heading(line_a, point)
    return math.degrees(abs((turn + math.pi) % (2 * math.pi) - math.pi))


def _merge_diverge_overlaps(net):
    """{(edge, edge): (kind, m2)} for two edges ending (merge) or starting (diverge)
    at the same junction whose lanes lie on each other, side by side."""
    edges, lanes = net["edges"], net["lanes"]
    found: dict[tuple[str, str], list] = {}
    for i, a in enumerate(lanes):
        for j in net["tree"].query(a["poly"]):
            j = int(j)
            b = lanes[j]
            if j <= i or b["edge"] == a["edge"]:
                continue
            ea, eb = edges[a["edge"]], edges[b["edge"]]
            kind = "merge" if ea["dst"] == eb["dst"] else "diverge" if ea["src"] == eb["src"] else None
            if kind is None:
                continue
            inter = a["poly"].intersection(b["poly"])
            if inter.area <= 1.0:
                continue
            entry = found.setdefault(tuple(sorted((a["edge"], b["edge"]))), [kind, 0.0, 0.0])
            entry[1] += inter.area
            entry[2] = max(entry[2], _angle(a["line"], b["line"], inter.centroid))
    return {key: (kind, area) for key, (kind, area, worst) in found.items() if worst <= SIDE_BY_SIDE_DEG}


def _long_junction_pairs(net):
    """{(edge, edge): (kind, m2)} for plain merges and diverges whose junction is at
    least LONG_JUNCTION_M long and whose paths through it, which should run side by
    side, come closer than their lanes are wide: two paths from neighbouring lanes
    to the two roads leaving a diverge, or from the two roads into neighbouring
    lanes of a merge. The keys are the two roads leaving or entering."""
    edges, inner = net["edges"], net["inner"]
    ins, outs = Counter(e["dst"] for e in edges.values()), Counter(e["src"] for e in edges.values())
    through = defaultdict(list)
    for path in net["through"]:
        through[edges[path[0]]["dst"]].append(path)
    found: dict[tuple[str, str], tuple[str, float]] = {}
    for junction, paths in through.items():
        kind = ("diverge" if ins[junction] == 1 and outs[junction] == 2 else
                "merge" if ins[junction] == 2 and outs[junction] == 1 else None)
        if kind is None:
            continue
        for i, a in enumerate(paths):
            for b in paths[i + 1:]:
                if kind == "diverge" and (a[2] == b[2] or abs(a[1] - b[1]) != 1):
                    continue
                if kind == "merge" and (a[0] == b[0] or abs(a[3] - b[3]) != 1):
                    continue
                (line_a, width_a), (line_b, width_b) = inner[a[4]], inner[b[4]]
                if max(line_a.length, line_b.length) < LONG_JUNCTION_M:
                    continue
                # Along the second path, short of its end: a merge's two paths
                # meet there on purpose.
                upto = 0.9 if kind == "diverge" else 0.8
                gap = min(line_a.distance(line_b.interpolate(upto * t / 30, normalized=True)) for t in range(31))
                if gap >= (width_a + width_b) / 2 - 0.5:
                    continue
                key = tuple(sorted((a[2], b[2]) if kind == "diverge" else (a[0], b[0])))
                area = line_a.buffer(width_a / 2, cap_style=2).intersection(
                    line_b.buffer(width_b / 2, cap_style=2)).area
                found[key] = (kind, max(found.get(key, (kind, 0.0))[1], area))
    return found


class _Osm:
    """The downloaded OSM, in the network's coordinates, open for moving ramp ends."""

    def __init__(self, path, location):
        from pyproj import Transformer
        from shapely.geometry import LineString
        from shapely.strtree import STRtree

        self.tree = ET.parse(path)
        self.root = self.tree.getroot()
        children = list(self.root)
        self.insert_at = max((i for i, child in enumerate(children) if child.tag == "node"), default=-1) + 1
        self.nodes = {n.get("id"): n for n in self.root.iter("node")}
        self.ways = {w.get("id"): w for w in self.root.iter("way")}
        self.tags = {wid: {t.get("k"): t.get("v") for t in w.findall("tag")} for wid, w in self.ways.items()}
        self.node_ways = defaultdict(set)
        for wid, way in self.ways.items():
            for nd in way.findall("nd"):
                self.node_ways[nd.get("ref")].add(wid)
        ox, oy = map(float, location["netOffset"].split(","))
        to_net = Transformer.from_crs("EPSG:4326", location["projParameter"], always_xy=True)
        self.to_geo = Transformer.from_crs(location["projParameter"], "EPSG:4326", always_xy=True)
        self.offset = (ox, oy)
        ids = list(self.nodes)
        xs, ys = to_net.transform([float(self.nodes[i].get("lon")) for i in ids],
                                  [float(self.nodes[i].get("lat")) for i in ids])
        self.xy = {i: (x + ox, y + oy) for i, x, y in zip(ids, xs, ys)}
        self.next_id = NEW_NODE_ID
        # Road ways, for finding the main road beside a ramp.
        self.road_ids = [wid for wid in self.ways if "highway" in self.tags[wid] and len(self.refs(wid)) > 1
                         and all(r in self.xy for r in self.refs(wid))]
        self.road_lines = [LineString([self.xy[r] for r in self.refs(wid)]) for wid in self.road_ids]
        self.road_tree = STRtree(self.road_lines)

    def refs(self, wid):
        return [nd.get("ref") for nd in self.ways[wid].findall("nd")]

    def set_refs(self, wid, refs):
        way = self.ways[wid]
        old = way.findall("nd")
        tail = old[0].tail if old else None
        for nd in old:
            self.node_ways[nd.get("ref")].discard(wid)
            way.remove(nd)
        for index, ref in enumerate(refs):
            element = ET.Element("nd", ref=ref)
            element.tail = tail
            way.insert(index, element)
            self.node_ways[ref].add(wid)

    def add_node(self, x, y):
        self.next_id += 1
        nid = str(self.next_id)
        lon, lat = self.to_geo.transform(x - self.offset[0], y - self.offset[1])
        element = ET.Element("node", id=nid, lat=f"{lat:.8f}", lon=f"{lon:.8f}", version="1", visible="true")
        element.tail = "\n  "
        self.root.insert(self.insert_at, element)
        self.insert_at += 1
        self.nodes[nid] = element
        self.xy[nid] = (x, y)
        return nid

    def line(self, refs):
        """The polyline through refs, and the distance along it to each of them."""
        from shapely.geometry import LineString

        points = [self.xy[r] for r in refs]
        along = [0.0]
        for a, b in zip(points, points[1:]):
            along.append(along[-1] + math.dist(a, b))
        return LineString(points), along

    def write(self, path):
        self.tree.write(path, encoding="utf-8", xml_declaration=True)


# =========================
# THE RULE
# =========================

def _travel_refs(osm, edge):
    """The nodes of an edge's OSM way, in the direction the edge runs."""
    refs = osm.refs(edge["way"])
    return refs[::-1] if edge["rev"] else refs


def _ramp_pieces(net, ramp_way, rev, ramp_line):
    """(from, to, other edge): where along the ramp its lanes lie on lanes running the same way."""
    from shapely.geometry import Point

    edges, pieces = net["edges"], []
    for a in net["lanes"]:
        ea = edges[a["edge"]]
        if ea["way"] != ramp_way or ea["rev"] != rev:
            continue
        for j in net["tree"].query(a["poly"]):
            b = net["lanes"][int(j)]
            if edges[b["edge"]]["way"] == ramp_way:
                continue
            inter = a["poly"].intersection(b["poly"])
            if inter.area <= 0.5 or _angle(a["line"], b["line"], inter.centroid) > SIDE_BY_SIDE_DEG:
                continue
            along = [ramp_line.project(Point(c)) for part in getattr(inter, "geoms", [inter])
                     if part.geom_type == "Polygon" for c in part.exterior.coords]
            if along:
                pieces.append((min(along), max(along), b["edge"]))
    return pieces


def _overlap_start(pieces, length, at_end):
    """Where the overlap that reaches the ramp's end (merge) or start (diverge)
    begins, and the piece that sets it; (None, None) when none reaches it."""
    if not pieces:
        return None, None
    if at_end:
        ordered = sorted(pieces, key=lambda p: -p[1])
        if ordered[0][1] < length - 40:
            return None, None
        cut, piece = ordered[0][0], ordered[0]
        grown = True
        while grown:
            grown = False
            for p in ordered:
                if p[1] >= cut - 5 and p[0] < cut:
                    cut, piece, grown = p[0], p, True
        return cut, piece
    ordered = sorted(pieces, key=lambda p: p[0])
    if ordered[0][0] > 40:
        return None, None
    cut, piece = ordered[0][1], ordered[0]
    grown = True
    while grown:
        grown = False
        for p in ordered:
            if p[0] <= cut + 5 and p[1] > cut:
                cut, piece, grown = p[1], p, True
    return cut, piece


def _main_way(osm, point, heading, highway, ramp_way):
    """(way id, nodes in travel order) of the nearest road way running with the ramp at point.

    Not simply the overlapping edge's way: geometry removal joins edges of
    several OSM ways under the first one's id. A way of the main road's own
    highway class is preferred to any other.
    """
    candidates = [int(i) for i in osm.road_tree.query(point.buffer(MAIN_WAY_SEARCH_M))]
    for wanted in (highway, None):
        best = None
        for index in candidates:
            wid, line = osm.road_ids[index], osm.road_lines[index]
            if wid == ramp_way or (wanted and osm.tags[wid].get("highway") != wanted):
                continue
            distance = line.distance(point)
            if distance > MAIN_WAY_SEARCH_M or (best and distance >= best[0]):
                continue
            turn = math.degrees(abs((_heading(line, point) - heading + math.pi) % (2 * math.pi) - math.pi))
            oneway = (osm.tags[wid].get("oneway") in ("yes", "true", "1")
                      or osm.tags[wid].get("highway") in ("motorway", "motorway_link"))
            if turn < 45:
                best = (distance, wid, osm.refs(wid))
            elif turn > 135 and not oneway:
                best = (distance, wid, osm.refs(wid)[::-1])
        if best:
            return best[1], best[2]
    return None


def _plan(net, pairs, osm, keep, hidden=frozenset(), keep_lanes=frozenset()):
    """Move every merge and diverge point the rule allows in osm. Return (moves, skipped).

    hidden: the pairs whose overlap netconvert put inside a long junction.
    keep_lanes: the moves ("way:kind") made with the road between the new point
    and the old one keeping its lanes.
    """
    from shapely.geometry import Point

    edges, junctions = net["edges"], net["junctions"]
    moves, skipped, seen = [], [], set()
    for kind in ("merge", "diverge"):
        for (a, b), area in sorted(((k, v[1]) for k, v in pairs.items() if v[0] == kind),
                                   key=lambda item: -item[1]):
            meet = edges[a]["dst"] if kind == "merge" else edges[a]["src"]
            label = f"{kind} {a} | {b} at {meet}"
            if meet not in osm.nodes:
                skipped.append((label, "in a joined junction"))
                continue
            if junctions[meet][0] == "traffic_light":
                skipped.append((label, "at a traffic light"))
                continue
            # Only a plain merge (two roads in, one out) or diverge (one in,
            # two out): wherever more roads meet, moving the point changes who
            # can turn where. A dead end on the far side - nothing going on
            # from a merge, nothing coming into a diverge, as on the edge of
            # the area - is plain too: there is no one there to turn.
            ins = sum(1 for e in edges.values() if e["dst"] == meet)
            outs = sum(1 for e in edges.values() if e["src"] == meet)
            plain = (ins == 2 and outs <= 1) if kind == "merge" else (ins <= 1 and outs == 2)
            if not plain:
                skipped.append((label, f"not a plain {kind}"))
                continue
            # The ramp is the road whose OSM way ends (merge) or starts
            # (diverge) there: a *_link before anything else, then the narrower.
            ramps = [e for e in (a, b) if edges[e]["way"] in osm.ways
                     and _travel_refs(osm, edges[e])[-1 if kind == "merge" else 0] == meet]
            ramps.sort(key=lambda e: ("_link" not in edges[e]["type"], edges[e]["lanes"]))
            if not ramps:
                skipped.append((label, "no OSM way ending there"))
                continue
            ramp = ramps[0]
            other = b if ramp == a else a
            ramp_way, rev = edges[ramp]["way"], edges[ramp]["rev"]
            if (ramp_way, kind) in seen:
                continue
            seen.add((ramp_way, kind))
            if f"{ramp_way}:{kind}" in keep:
                skipped.append((label, "changed where traffic can go when moved"))
                continue

            refs = _travel_refs(osm, edges[ramp])
            ramp_line, along = osm.line(refs)
            if (a, b) in hidden:
                # No ordinary lanes overlap to measure: the overlap ends where
                # OSM's line is clear of the roads at the meeting point.
                need = LANE_WIDTH_M * (edges[ramp]["lanes"] + edges[other]["lanes"]) / 2
                cut, piece = _clear_point(osm, refs, ramp_way, meet, kind, need), (None, None, other)
            else:
                cut, piece = _overlap_start(_ramp_pieces(net, ramp_way, rev, ramp_line),
                                            ramp_line.length, kind == "merge")
            if cut is None:
                skipped.append((label, "overlap not reaching the meeting point"))
                continue
            # The road beside the ramp where the overlap starts must be the
            # edge that reaches the meeting point: no junction in between.
            if piece[2] != other:
                skipped.append((label, "overlap beside more than one edge"))
                continue
            span = ramp_line.length - cut if kind == "merge" else cut
            if span < MIN_OVERLAP_M:
                skipped.append((label, f"overlap less than {MIN_OVERLAP_M:g} m"))
                continue
            dropped = [r for r, s in zip(refs, along) if (s > cut + 0.5 if kind == "merge" else s < cut - 0.5)]
            if any(osm.node_ways[r] - {ramp_way} for r in dropped if r != meet):
                skipped.append((label, "another road meeting the ramp inside the overlap"))
                continue

            p = ramp_line.interpolate(cut)
            found = _main_way(osm, p, _heading(ramp_line, p), edges[piece[2]]["type"].replace("highway.", ""),
                              ramp_way)
            if found is None:
                skipped.append((label, "no OSM way of the main road beside it"))
                continue
            main_way, main_refs = found
            main_line, main_along = osm.line(main_refs)
            at_p, gap = main_line.project(p), main_line.distance(p)
            if meet in main_refs:
                at_meet = main_along[main_refs.index(meet)]
                room = (at_meet - ROOM_M) - at_p if kind == "merge" else at_p - (at_meet + ROOM_M)
            else:
                room = (main_line.length - 1) - at_p if kind == "merge" else at_p - 1
            if room < ROOM_M:
                skipped.append((label, "no room on the main road before the meeting point"))
                continue
            connector = min(max(CONNECTOR_PER_GAP * gap, CONNECTOR_MIN_M), CONNECTOR_MAX_M, room)
            at_q = at_p + connector if kind == "merge" else at_p - connector

            # Q, the new meeting point on the main road: an existing node of it
            # within 2 m, or a new one.
            q = next((r for r, t in zip(main_refs, main_along) if abs(t - at_q) <= 2), None)
            if q is None:
                qp = main_line.interpolate(at_q)
                q = osm.add_node(qp.x, qp.y)
                stored = osm.refs(main_way)
                stored_line, stored_along = osm.line(stored)
                at = max((i for i, t in enumerate(stored_along)
                          if t < stored_line.project(Point(qp.x, qp.y))), default=0) + 1
                osm.set_refs(main_way, stored[:at] + [q] + stored[at:])
            # P, where the ramp now ends (merge) or begins (diverge).
            near_p = next(((r, s) for r, s in zip(refs, along) if abs(s - cut) <= 2 and r != meet), None)
            p_node, kept_to = near_p if near_p else (osm.add_node(p.x, p.y), cut)
            if kind == "merge":
                new = [r for r, s in zip(refs, along) if s < kept_to - 0.01 and r != p_node] + [p_node, q]
            else:
                new = [q, p_node] + [r for r, s in zip(refs, along) if s > kept_to + 0.01 and r != p_node]
            osm.set_refs(ramp_way, new[::-1] if rev else new)
            kept = (f"{ramp_way}:{kind}" in keep_lanes
                    and _keep_lanes(net, osm, ramp_way, main_way, q, meet, kind, other))
            moves.append({"kind": kind, "ramp": ramp, "ramp_way": ramp_way, "main_way": main_way,
                          "meet": meet, "q": q, "overlap_m": round(span, 1), "area_m2": round(area, 1),
                          "long_junction": (a, b) in hidden, "kept_lanes": kept})
    return moves, skipped


def _clear_point(osm, refs, ramp_way, meet, kind, need):
    """Where along the ramp (from its start, in travel order) its OSM line is first
    `need` m clear of every other way at the meeting point, going back from it
    (merge) or on from it (diverge); None if it never is."""
    ramp_line, _ = osm.line(refs)
    others = [osm.line(osm.refs(w))[0] for w in osm.node_ways[meet] if w != ramp_way and w in osm.ways]
    if not others:
        return None
    s = 0.5
    while s < ramp_line.length:
        at = ramp_line.length - s if kind == "merge" else s
        if min(line.distance(ramp_line.interpolate(at)) for line in others) >= need:
            return at
        s += 0.5
    return None


def _keep_lanes(net, osm, ramp_way, main_way, q, meet, kind, main_edge):
    """Hand the main road between Q and the old meeting point to the way on the
    old point's far side - the approach of a diverge, the joined road of a merge -
    when that has a different number of lanes. Only for one-way ways that run the
    way they are stored; anything else is left. True when it did."""
    edges = net["edges"]
    far_edges = [e for e, v in edges.items() if (v["src"] == meet if kind == "merge" else v["dst"] == meet)]
    if len(far_edges) != 1 or edges[far_edges[0]]["lanes"] == edges[main_edge]["lanes"]:
        return False
    stored = osm.refs(main_way)
    far_ways = [w for w in osm.node_ways[meet] if w not in (ramp_way, main_way)]
    if meet not in stored or q not in stored or len(far_ways) != 1:
        return False
    far_way = far_ways[0]
    far = osm.refs(far_way)
    iq, im = stored.index(q), stored.index(meet)
    if kind == "merge":
        if not (iq < im == len(stored) - 1 and far[0] == meet):
            return False
        osm.set_refs(main_way, stored[:iq + 1])
        osm.set_refs(far_way, stored[iq:] + far[1:])
    else:
        if not (im == 0 < iq and far[-1] == meet):
            return False
        osm.set_refs(far_way, far + stored[1:iq + 1])
        osm.set_refs(main_way, stored[iq:])
    return True


# =========================
# THE CHECK
# =========================

def _within(net, start, limit):
    """Edges reachable from the end of start within limit metres, with the edge before each."""
    best, parent, heap = {start: 0.0}, {start: None}, [(0.0, start)]
    while heap:
        distance, edge = heapq.heappop(heap)
        if distance > best.get(edge, math.inf):
            continue
        for target in net["next"][edge]:
            reach = distance + net["edges"][target]["length"]
            if reach <= limit and reach < best.get(target, math.inf):
                best[target], parent[target] = reach, edge
                heapq.heappush(heap, (reach, target))
    return best, parent


def _changed_trips(before, after, moves):
    """The moves ("way:kind") that changed a trip near them; empty when none did.

    Trips run between edges the moves left exactly as they were (same id, same
    lane shapes) within NEAR_M of a moved point. A trip that differs is put down
    to the moved point nearest the edges on it that did change.
    """
    from shapely.geometry import Point

    stable = {e for e, v in before["edges"].items()
              if e in after["edges"] and after["edges"][e]["shapes"] == v["shapes"]}
    points = {f"{m['ramp_way']}:{m['kind']}": Point(before["junctions"][m["meet"]][1:]) for m in moves}
    near = [e for e in sorted(stable)
            if min(before["edges"][e]["line"].distance(p) for p in points.values()) <= NEAR_M]

    def culprit(net, parent, target):
        changed, edge = [], target
        while edge is not None:
            if edge not in stable:
                changed.append(net["edges"][edge]["line"])
            edge = parent[edge]
        if not changed:
            return None
        return min(points, key=lambda k: min(line.distance(points[k]) for line in changed))

    blamed = set()
    for start in near:
        for first, second in ((before, after), (after, before)):
            reached, parent = _within(first, start, TRIP_M)
            wide, _ = _within(second, start, TRIP_SLACK_M)
            for target in reached:
                if target in stable and target != start and target not in wide:
                    key = culprit(first, parent, target)
                    if key:
                        blamed.add(key)
    return blamed


def _lane_gaps(after, moves):
    """The moves ("way:kind") after which the road between the new point Q and the
    old meeting point has, somewhere, fewer lanes than the road beyond the old
    point: the exit lane of a diverge ending at the old point and the ramp leaving
    later, or the road after a merge narrowing before it widens again."""
    edges = after["edges"]
    ins, outs = defaultdict(list), defaultdict(list)
    for eid, v in edges.items():
        ins[v["dst"]].append(eid)
        outs[v["src"]].append(eid)
    gaps = set()
    for m in moves:
        old, q = m["meet"], m["q"]
        if len(ins[old]) != 1 or len(outs[old]) != 1:
            continue                     # joined into the road, or still a junction
        diverge = m["kind"] == "diverge"
        beyond = edges[ins[old][0] if diverge else outs[old][0]]["lanes"]
        chain, node = [], old
        while node != q and len(chain) < 20 and len((outs if diverge else ins)[node]) == 1:
            edge = (outs if diverge else ins)[node][0]
            chain.append(edges[edge]["lanes"])
            node = edges[edge]["dst" if diverge else "src"]
        if node == q and chain and min(chain) < beyond:
            gaps.add(f"{m['ramp_way']}:{m['kind']}")
    return gaps
