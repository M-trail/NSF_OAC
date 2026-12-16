"""
File: generation/roadrunner/convert.py

Purpose:
- The .xodr RoadRunner made, as a SUMO network whose lanes, junctions and
  connections are the .xodr's. netconvert reads the .xodr (--opendrive-files);
  what it gets wrong is put right by the node, edge and connection files
  written here (pipeline.py runs it). From the development checks'
  rr_osm_2610311/scripts/xodr_to_net.py.

netconvert alone gets these things wrong:
- Roads under 1 m between junctions (RoadRunner leaves 31 in College Park): it stretches their lanes across the
  junction, up to 12.7 m. They are folded into the junction first (fold.py); netconvert reads the folded copy.
- Junction outlines: it draws its own, and where roads leave a junction at a shallow angle it makes them far
  longer than RoadRunner's (up to about 100 m), so the SUMO lanes stop short of the .xodr's roads. Here each
  .xodr junction's outline (its connecting lanes, each its centre line plus and minus half its width, and a
  thin strip beyond every road end that meets it, with a slit kept clear along every lane meeting it up to its
  end) is given as that node's shape. Where two roads meet without a junction, or netconvert split a road, it
  draws an outline of up to about 6 m and cuts the lanes there; here such a node gets a strip 10 cm deep across
  the lanes, at the lanes' own ends, instead.
- Lanes whose width or lateral position changes along the road (RoadRunner's turn-lane tapers): SUMO lanes have
  one width, and netconvert does not follow these. Here every SUMO lane gets the .xodr lane's centre line as its
  shape (a first netconvert run tells which SUMO lane each .xodr lane became).
- Junction connections: at a few busy junctions it drops lane-to-lane movements the .xodr has, adds its own
  where RoadRunner left out a lane link, and gives two movements one shape. Here every connection through a
  junction is one .xodr movement, from lane to lane, with that connecting lane's centre line as its shape; the
  connections netconvert made that the .xodr does not have are deleted. Movements an OSM turn restriction
  forbids are left out. About 200 of RoadRunner's connecting lanes break sideways part way (a laneOffset step, up
  to 14 m); their SUMO paths break the same way. Smooth curves between such a path's ends were tried
  (2026-11-01) and left out: the crossing curves made SUMO jam at College Park's junction 2865 (8 teleports
  instead of 1).
netconvert adds no U-turns the .xodr does not have (--no-turnarounds); x, y stay the .xodr's.

Measured on College Park's major roads against RoadRunner's .xodr (development checks rr_osm_2610311 summary.txt 8):
SUMO road lanes more than 0.5 m off 20 -> 2, junction path points within 5 cm 98.94 -> 99.53 %, all 6,857
junction connections the .xodr's.
"""

from __future__ import annotations

import os
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

import numpy as np
import shapely
import shapely.ops

from .fold import lane_centres, lane_link, nearest_lane, travel
from .xodr_lanes import read_lanes

CAP = 0.3  # depth of the strip added beyond each road end, m
CAP_WIDTH = 1.0  # the least width of that strip, so a lane opening from nothing there still meets it, m
CLEAR = 0.1  # half width of the slit kept along the centre line of each lane meeting a junction, m
CLEAR_END = 0.02  # how short of the lane's end that slit stops, so the outline crosses the lane there, m
CLEAR_PAST = 0.5  # how far past the outline the slit runs where it goes on beyond a short road's far end, m
CLEAR_REACH = 60.0  # the farthest it is looked for there, m
JOINT = 0.05  # half depth of the strip across the lanes where two roads meet without a junction, m
MIN_PIECE = 0.3  # the least length of .xodr lane a piece of a split road is given, m; longer than the joint strip (2 * JOINT)
LANE_TYPES = ("driving", "restricted", "bidirectional")  # the types netconvert keeps by default

# netconvert reading the .xodr. --tls.join and --tls.default-type actuated as in the OSM conversion
# (netconvert.py); the rest keeps the .xodr's positions, lanes and junction paths.
XODR_FLAGS = ["--opendrive.internal-shapes", "true", "--opendrive.curve-resolution", "0.5",
              "--no-turnarounds", "true", "--offset.disable-normalization", "true",
              "--output.original-names", "true", "--tls.join", "true", "--tls.default-type", "actuated"]


def lane_polygon(xy, heading, width):
    normal = np.column_stack([-np.sin(heading), np.cos(heading)]) * (width / 2)[:, None]
    return shapely.make_valid(shapely.Polygon(np.vstack([xy + normal, (xy - normal)[::-1]])))


def junction_shapes(xodr) -> tuple[dict, Counter]:
    """Per junction: its connecting lanes, plus a strip just beyond the end of every lane that meets it, with a
    slit kept clear along the centre line of each of those lanes up to CLEAR_END short of its end.

    netconvert cuts a lane where its centre line last crosses the outline coming from the junction, and
    stretches a lane whose centre line does not reach it. So the outline may touch such a centre line only at
    the lane's own end: then every lane ends where the .xodr's does. The slit does that wherever something else
    of the outline lies on the lane - a connecting lane leaving alongside its last metres, another road's strip
    where two roads meeting here overlap, or what joining the outline's pieces adds - and leaves the rest of
    the outline whole (until 2026-11-04 the last 50 m of those lanes were taken out whole, which broke outlines
    into pieces that a convex hull then joined across the lanes: lanes cut up to 14 m short in Arlington).
    Pieces holding no lane's end are dropped; pieces holding ends that still lie apart are joined by their
    convex hull, slit again."""
    ends = {}
    for road in ET.parse(xodr).getroot().findall("road"):
        for tag, at in (("predecessor", 0), ("successor", -1)):
            link = road.find(f"link/{tag}")
            if road.get("junction", "-1") == "-1" and link is not None and link.get("elementType") == "junction":
                ends[(road.get("id"), at)] = link.get("elementId")
    parts, caps, slits, tails = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    for ln in read_lanes(xodr, step=0.5):
        if len(ln.xy) < 2:
            continue
        if ln.junction != "-1":
            poly = lane_polygon(ln.xy, ln.heading, ln.width)
            if not poly.is_empty:
                parts[ln.junction].append(poly)
            continue
        along = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(ln.xy, axis=0).T))])
        line = shapely.LineString(ln.xy)
        for at in (0, -1):
            jid = ends.get((ln.road, at))
            if jid is None:
                continue
            h = ln.heading[at] - (np.pi if ln.lane_id > 0 else 0.0)  # the road's own direction there
            out = np.array([np.cos(h), np.sin(h)]) * (CAP if at == -1 else -CAP)
            half = max(ln.width[at], CAP_WIDTH) / 2
            normal = np.array([-np.sin(ln.heading[at]), np.cos(ln.heading[at])]) * half
            edge = np.array([ln.xy[at] + normal, ln.xy[at] - normal])
            caps[jid].append(shapely.MultiPoint(np.vstack([edge, edge + out])).convex_hull)
            if along[-1] > 2 * CLEAR_END:
                keep = (CLEAR_END, along[-1]) if at == 0 else (0.0, along[-1] - CLEAR_END)
                slits[jid].append(shapely.ops.substring(line, *keep))
                # and on past the lane's other end, unless that end meets this junction too: a road of a few
                # metres can lie wholly on the outline, and a slit ending inside it would be a hole, which the
                # outline's edge closes again (College Park road 1233, 3.1 m: its lane cut to 0.1 m)
                if ends.get((ln.road, -1 - at)) != jid:
                    far = -1 - at
                    step = ln.xy[far] - ln.xy[far + 1 if far == 0 else far - 1]
                    norm = np.hypot(*step)
                    if norm > 1e-9:
                        tails[jid].append((ln.xy[far], step / norm))
    shapes, report = {}, Counter()
    for jid in parts.keys() | caps.keys():
        area = shapely.union_all(parts[jid] + caps[jid]).buffer(0.01)
        if area.geom_type != "Polygon":  # close gaps under 1 m
            area = area.buffer(0.5).buffer(-0.5)
        lines = list(slits[jid])
        edge_of = shapely.boundary(area)
        for p, d in tails[jid]:
            if not area.buffer(CLEAR).covers(shapely.Point(p)):
                continue  # the lane's other end lies off this outline: its slit runs out of it along the lane
            ray = shapely.LineString([p, p + d * CLEAR_REACH])
            out = [ray.project(shapely.Point(q)) for q in shapely.get_coordinates(ray.intersection(edge_of))]
            reach = min([u for u in out if u > 1e-6], default=CLEAR_REACH) + CLEAR_PAST
            lines.append(shapely.LineString([p, p + d * reach]))
            report["slits run on past a short road's far end"] += 1
        clear = (shapely.union_all([g.buffer(CLEAR, cap_style="flat") for g in lines]) if lines
                 else shapely.Polygon())
        cut = area.difference(clear)
        report["outlines with lanes kept clear"] += cut.area < area.area - 0.01
        pieces = [g for g in getattr(cut, "geoms", [cut]) if g.geom_type == "Polygon" and not g.is_empty]
        holding = [g for g in pieces if any(g.intersects(c) for c in caps[jid])]
        report["outline pieces holding no lane end, dropped"] += len(pieces) - len(holding)
        if len(holding) > 1:  # ends that still lie apart: their hull, slit again
            report["outlines joined by their hull"] += 1
            cut = shapely.union_all(holding).convex_hull.buffer(0.01).difference(clear)
            holding = sorted((g for g in getattr(cut, "geoms", [cut]) if g.geom_type == "Polygon"),
                             key=lambda g: -g.area)
            if len(holding) > 1:
                report["outlines still apart: the largest piece kept"] += 1
        if not holding:
            holding = [area]
            report["outlines with nothing left: kept unslit"] += 1
        shapes[jid] = shapely.simplify(shapely.Polygon(max(holding, key=lambda g: g.area).exterior), 0.02)
    report["junction outlines"] = len(shapes)
    return shapes, report


def joint_shapes(xodr, net_path) -> dict:
    """Per node netconvert made where two roads meet without a junction (or where it split a road): a strip
    JOINT deep on each side of the meeting line, across every lane there, so the lanes end and start there
    instead of where netconvert's own outline (up to about 6 m long) cuts them.

    Where the node is a road's end, the strip lies across each lane's own end: the lane's first point as it is
    driven at the edge's start, its last at the edge's end. netconvert puts such a node on the road's reference
    line, which a laneOffset can move metres away from the lanes; until 2026-11-04 the strip lay across the
    lane point nearest the node, which on a short road moved by step 3 was its far end (College Park road 573,
    2.4 m, its lanes 6.4 m off its line: a strip 7 m long, lanes cut up to 4.9 m short). Where netconvert split
    a road (a node id with #), the strip lies across the lane point nearest the node."""
    centres = {(ln.road, ln.lane_id): ln for ln in read_lanes(xodr, step=0.25, types=LANE_TYPES) if ln.junction == "-1"}
    junctions = {J.get("id") for J in ET.parse(xodr).getroot().findall("junction")}
    net = ET.parse(net_path).getroot()
    nodes = {j.get("id"): (float(j.get("x")), float(j.get("y"))) for j in net.findall("junction")
             if j.get("type") != "internal" and j.get("id") not in junctions}
    strips = defaultdict(list)
    for e in net.findall("edge"):
        if e.get("function") == "internal":
            continue
        for at_start, node in ((True, e.get("from")), (False, e.get("to"))):
            if node not in nodes:
                continue
            for lane in e.findall("lane"):
                road, _, lid = lane.find("param[@key='origId']").get("value").rpartition("_")
                ln = centres.get((road, int(lid)))
                if ln is None:
                    continue
                if "#" in node:  # netconvert split the road here: the lane point across the split
                    k = int(np.argmin(np.hypot(*(ln.xy - nodes[node]).T)))
                else:  # the road's end: right lanes (negative ids) are driven with the road, left lanes against it
                    k = 0 if at_start == (int(lid) < 0) else len(ln.xy) - 1
                d = np.array([np.cos(ln.heading[k]), np.sin(ln.heading[k])])
                n = np.array([-d[1], d[0]]) * ln.width[k] / 2
                p = ln.xy[k]
                strips[node].append(np.array([p + n - JOINT * d, p + n + JOINT * d, p - n + JOINT * d, p - n - JOINT * d]))
    return {node: shapely.MultiPoint(np.vstack(s)).convex_hull for node, s in strips.items()}


def patch_indices(xodr) -> dict:
    """(road, lane id) -> the index the lane has on its SUMO edge when netconvert applies an edge or connection
    file: it does so before it drops the lanes narrower than its least width (--opendrive.min-width, 1.8 m; a
    lane opening from nothing along the road, as RoadRunner draws turn lanes), so there every lane of the
    road's side of the types it keeps still counts, the rightmost as driven first: right lanes -n .. -1 (driven
    with the road), left lanes n .. 1 (against it). The network it writes numbers only the lanes it kept."""
    side = defaultdict(set)
    for ln in read_lanes(xodr, step=10.0, types=LANE_TYPES):
        if ln.junction == "-1":
            side[(ln.road, ln.lane_id < 0)].add(ln.lane_id)
    return {(road, lid): k for (road, right), ids in side.items() for k, lid in enumerate(sorted(ids, reverse=not right))}


def lane_shapes(xodr, net_path) -> dict:
    """Per SUMO lane (its origId is road_lane): the .xodr lane's centre line, x, y, z, in the direction it is
    driven. A road netconvert kept whole gets the whole lane; a road it split (ids ending #0, #1, ...) gets,
    per piece, the part between its two ends: where a split node (id with #) lies across the lane, or the
    lane's own end nearer to that end of the piece (a road with both ends on one junction is split too, so
    the junction's position cannot tell the two ends apart). Thinned so no point moves more than 1 cm
    (heights included).

    Keyed by the index the lane has when netconvert applies an edge file: it does so before it drops the lanes
    narrower than its least width (a lane opening from nothing along the road, as RoadRunner draws turn
    lanes), so there every lane of the road's side still counts, the rightmost as driven first. Keyed by the
    index the network shows (until 2026-11-04), the lanes beside such a lane took their neighbours' shapes,
    3.5 m off (Arlington: 5 lanes on 3 roads)."""
    centre = {(ln.road, str(ln.lane_id)): ln for ln in read_lanes(xodr, step=0.5, types=LANE_TYPES) if ln.junction == "-1"}
    patch = patch_indices(xodr)
    net = ET.parse(net_path).getroot()
    node_xy = {j.get("id"): shapely.Point(float(j.get("x")), float(j.get("y"))) for j in net.findall("junction")
               if j.get("type") != "internal"}
    out = defaultdict(dict)
    for e in net.findall("edge"):
        if e.get("function") == "internal":
            continue
        for lane in e.findall("lane"):
            road, _, lane_id = lane.find("param[@key='origId']").get("value").rpartition("_")
            c = centre[(road, lane_id)]
            s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(c.xy, axis=0).T))])
            if "#" in e.get("id"):
                line = shapely.LineString(c.xy)
                # netconvert writes an edge's shape only when it is not the straight line between its nodes;
                # the lane's own shape from the first run has the piece's ends too
                piece = (e.get("shape") or lane.get("shape")).split()
                ends = []
                for node, at in ((e.get("from"), piece[0]), (e.get("to"), piece[-1])):
                    if "#" in node:
                        ends.append(line.project(node_xy[node]))
                    else:  # the lane's end nearer to this end of the piece
                        p = shapely.Point([float(v) for v in at.split(",")[:2]])
                        ends.append(0.0 if p.distance(shapely.Point(c.xy[0])) <= p.distance(shapely.Point(c.xy[-1])) else s[-1])
                s0, s1 = sorted(ends)
                if s1 - s0 < MIN_PIECE:
                    # netconvert split the road where it ends (a lane widening from 0 near the end of a road): a
                    # shape of no length is ignored, and netconvert then draws the piece along the whole road
                    # (Kenilworth Avenue, 2026-11-01: 107 m). It gets MIN_PIECE of the lane there instead; a
                    # piece no longer than the joint strip around the split node is cut away and ignored the same way.
                    mid = min(max((s0 + s1) / 2, MIN_PIECE / 2), s[-1] - MIN_PIECE / 2)
                    s0, s1 = max(mid - MIN_PIECE / 2, 0.0), min(mid + MIN_PIECE / 2, s[-1])
            else:
                s0, s1 = 0.0, s[-1]
            q = np.concatenate([[s0], s[(s > s0) & (s < s1)], [s1]])
            pts = np.column_stack([np.interp(q, s, c.xy[:, 0]), np.interp(q, s, c.xy[:, 1]), np.interp(q, s, c.z)])
            if int(lane_id) > 0:  # a left lane is driven against the road's direction
                pts = pts[::-1]
            out[e.get("id")][str(patch[(road, int(lane_id))])] = " ".join(f"{x:.3f},{y:.3f},{z:.3f}"
                                                                           for x, y, z in thin(pts, 0.01))
    return out


def connection_patch(xodr, net_path, deleted) -> tuple[str, Counter]:
    """The connections through every junction as the .xodr has them (see the module text). deleted: the
    (from edge, to edge) pairs an OSM turn restriction forbids. Returns the connection file's text and a
    count of what was done."""
    root = ET.parse(xodr).getroot()
    roads = {r.get("id"): r for r in root.findall("road")}
    centres = lane_centres(xodr)
    patch = patch_indices(xodr)
    net = ET.parse(net_path).getroot()
    sumo, to_node, to_patch = defaultdict(list), {}, {}
    for e in net.findall("edge"):
        if e.get("function") == "internal":
            continue
        to_node[e.get("id")] = e.get("to")
        for ln in e.findall("lane"):
            road, _, lid = ln.find("param[@key='origId']").get("value").rpartition("_")
            sumo[(road, int(lid))].append((e.get("id"), int(ln.get("index")), e.get("from"), e.get("to")))
            # connections are written with the lane numbers netconvert has when it reads them (patch_indices)
            to_patch[(e.get("id"), int(ln.get("index")))] = patch.get((road, int(lid)), int(ln.get("index")))
    report, want = Counter(), {}
    junctions = {J.get("id") for J in root.findall("junction")}
    for J in root.findall("junction"):
        jid = J.get("id")
        for c in J.findall("connection"):
            C = roads[c.get("connectingRoad")]
            far = "successor" if c.get("contactPoint") == "start" else "predecessor"
            to = C.find(f"link/{far}")
            for ll in c.findall("laneLink"):
                a, cl = int(ll.get("from")), int(ll.get("to"))
                if (C.get("id"), cl) not in centres:
                    report["connecting lane of a type netconvert drops"] += 1
                    continue
                pts = travel(centres[(C.get("id"), cl)], cl)
                b = lane_link(C, cl, far)
                if b is None:
                    b = nearest_lane(centres, to.get("elementId"), to.get("contactPoint"), pts[-1])
                    report["lane link left out by RoadRunner, nearest lane taken"] += 1
                src = [s for s in sumo.get((c.get("incomingRoad"), a), []) if s[3] == jid]
                dst = [s for s in sumo.get((to.get("elementId"), b), []) if s[2] == jid]
                if len(src) != 1 or len(dst) != 1:
                    report["no single SUMO lane at the junction"] += 1
                    continue
                key = (src[0][0], dst[0][0], src[0][1], dst[0][1])
                if key[:2] in deleted:
                    report["left out (turn restriction)"] += 1
                    continue
                if key in want:
                    report["two .xodr paths for one lane pair (first kept)"] += 1
                    continue
                want[key] = pts
    made = {(c.get("from"), c.get("to"), int(c.get("fromLane")), int(c.get("toLane"))) for c in net.findall("connection")
            if not c.get("from").startswith(":") and to_node.get(c.get("from")) in junctions}
    extra = made - set(want)
    report["movements"] = len(want)
    report["of them netconvert's first run missed"] = len(set(want) - made)
    report["netconvert's own, deleted"] = len(extra)
    lines = ["<connections>"]
    lines += [f'    <delete from="{f}" to="{t}" fromLane="{to_patch[(f, i)]}" toLane="{to_patch[(t, j)]}"/>'
              for f, t, i, j in sorted(extra)]
    for (f, t, i, j), pts in sorted(want.items()):
        shape = " ".join(f"{x:.3f},{y:.3f},{z:.3f}" for x, y, z in thin(pts, 0.01))
        lines.append(f'    <connection from="{f}" to="{t}" fromLane="{to_patch[(f, i)]}" toLane="{to_patch[(t, j)]}" '
                     f'shape="{shape}"/>')
    lines.append("</connections>")
    return "\n".join(lines) + "\n", report


def thin(pts, tol):
    """Douglas-Peucker in x, y and z: the kept points, none of the dropped ones further than tol from the line
    through its kept neighbours."""
    keep = np.zeros(len(pts), bool)
    keep[[0, -1]] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        a, b = pts[i], pts[j]
        ab = b - a
        t = np.clip((pts[i + 1:j] - a) @ ab / max(ab @ ab, 1e-12), 0, 1)
        dist = np.linalg.norm(pts[i + 1:j] - (a + t[:, None] * ab), axis=1)
        k = int(np.argmax(dist))
        if dist[k] > tol:
            keep[i + 1 + k] = True
            stack += [(i, i + 1 + k), (i + 1 + k, j)]
    return pts[keep]


def write_node_shapes(path, shapes: dict, digits: int) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write("<nodes>\n")
        for node, poly in sorted(shapes.items()):
            pts = " ".join(f"{x:.{digits}f},{y:.{digits}f}" for x, y in np.asarray(poly.exterior.coords)[:-1])
            f.write(f'    <node id="{node}" shape="{pts}"/>\n')
        f.write("</nodes>\n")


def write_lane_shapes(path, shapes: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write("<edges>\n")
        for eid, lanes in sorted(shapes.items()):
            f.write(f'    <edge id="{eid}">\n')
            for index, text in sorted(lanes.items()):
                f.write(f'        <lane index="{index}" shape="{text}"/>\n')
            f.write("    </edge>\n")
        f.write("</edges>\n")


def run_netconvert(netconvert: str, xodr, out, node_files, edge_files=(), con_files=(), config=None) -> None:
    """netconvert from the .xodr with the given patch files; its log beside the network, and with config the
    configuration that reproduces the run (written by a second run, as netconvert.run_netconvert does)."""
    stem = str(out)[: -len(".net.xml")] if str(out).endswith(".net.xml") else os.path.splitext(str(out))[0]
    cmd = [netconvert, "--opendrive-files", str(xodr), "--node-files", ",".join(map(str, node_files)),
           *XODR_FLAGS, "-o", str(out), "--log", stem + ".netconvert.log"]
    if edge_files:
        cmd += ["--edge-files", ",".join(map(str, edge_files))]
    if con_files:
        cmd += ["--connection-files", ",".join(map(str, con_files))]
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_window)
    if p.returncode or not os.path.isfile(out):
        raise RuntimeError(f"netconvert could not convert {os.path.basename(str(xodr))}: "
                           f"{(p.stderr or '').strip()[-1000:]}")
    if config:
        subprocess.run(cmd + ["--save-configuration", str(config), "--save-configuration.relative", "true"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_window)
