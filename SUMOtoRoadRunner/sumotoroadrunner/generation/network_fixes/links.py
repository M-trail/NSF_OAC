"""
File: generation/network_fixes/links.py

Purpose:
- Step 1 of the network fixes (fix_for_3d): a link drawn beside the road it
  joins or leaves, which the ramp fix (step 3) does not take, is made to join
  (or leave) where the two really come together (part), in a copy of the OSM.

Which links:
- The ramp fix moves plain merges and diverges (two roads in and one out, or
  the reverse) away from traffic lights. Every other link - meeting the road
  at a traffic light, at a junction where more roads meet, or in a joined
  junction - is taken here when its lanes lie on the road's lanes in the
  network by at least MIN_AREA_M2 (the overlap survey's merge, diverge and
  side-by-side pairs), and on its last stretch (merge) or first stretch
  (diverge) its OSM line runs closer to the road's line than half their widths
  together for at least MIN_RUN_M. Half their widths is 1.6 m a lane, the
  lanes of the two overlapping edges.
- Measured on College Park's major roads: the two links that had been picked
  by hand from the overlap pictures - the Metzerott Road link and the Campus
  Drive link - and no other.

The move:
- P is where the link's line, going towards its end, comes closer to the
  road's line than half their widths; the link is cut there and joined to the
  road at a node Q, 1.5 times the gap at P further on (10 to 30 m). A diverge
  is the same, mirrored. Q is put on the road way nearest P, or on one of that
  way's own nodes within SNAP_M, so no new pair of junctions a few metres
  apart is made. The road may be several ways in a row.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict

HALF_LANE_M, MIN_RUN_M, MAX_TURN_DEG, STEP_M, MIN_AREA_M2 = 1.6, 10.0, 45.0, 0.5, 10.0
LINKS = {"motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link"}
FACTOR, MIN_M, MAX_M, SNAP_M = 1.5, 10.0, 30.0, 8.0
NEW_NODE_ID = 990_000_000_000


def find_links(osm_path: str, net_path: str, overlap_rows: list[dict]) -> list[dict]:
    """[{case: "kind:link:road,...:half", junction, reason}] for every link the rule takes."""
    import numpy as np
    import pyproj
    import shapely

    net = ET.parse(net_path).getroot()
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    jtype = {j.get("id"): j.get("type") for j in net.findall("junction") if j.get("type") != "internal"}
    ins, outs = defaultdict(int), defaultdict(int)
    for e in edges.values():
        outs[e.get("from")] += 1
        ins[e.get("to")] += 1
    edge_ways = {}
    for eid, e in edges.items():
        ws = []
        for p in e.iter("param"):
            if p.get("key") == "origId":
                ws += p.get("value").split()
        m = re.match(r"^-?(\d+)", eid)
        edge_ways[eid] = ws or ([m.group(1)] if m else [])

    # the overlap survey: (link edge, "merge" or "diverge") -> {road edge: m2}, side-by-side kinds;
    # an overlap belongs to the end of the link it lies nearer
    lane_geom = {}
    for e in edges.values():
        for lane in e.findall("lane"):
            lane_geom[lane.get("id")] = (
                shapely.linestrings([tuple(map(float, p.split(",")[:2])) for p in lane.get("shape").split()]),
                float(lane.get("width", 3.2)))
    overlap = defaultdict(lambda: defaultdict(float))
    for row in overlap_rows:
        if row["kind"] not in ("merge", "diverge", "roads side by side"):
            continue
        la, lb = row["lane_a"], row["lane_b"]
        a, b = la.rsplit("_", 1)[0], lb.rsplit("_", 1)[0]
        if a not in edges or b not in edges:
            continue
        for (x, lx), (y, ly) in (((a, la), (b, lb)), ((b, lb), (a, la))):
            if "_link" in (edges[x].get("type") or "") and "_link" not in (edges[y].get("type") or ""):
                gx, wx = lane_geom[lx]
                gy, wy = lane_geom[ly]
                inter = shapely.intersection(shapely.buffer(gx, wx / 2, cap_style="flat"),
                                             shapely.buffer(gy, wy / 2, cap_style="flat"))
                t = shapely.line_locate_point(gx, shapely.centroid(inter), normalized=True) if not inter.is_empty else 1.0
                overlap[(x, "merge" if t > 0.5 else "diverge")][y] += float(row["area_m2"])

    osm = ET.parse(osm_path).getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways, tags = {}, {}
    for w in osm.findall("way"):
        t = {x.get("k"): x.get("v") for x in w.findall("tag")}
        if "highway" in t:
            ways[w.get("id")] = [nd.get("ref") for nd in w.findall("nd") if nd.get("ref") in nodes]
            tags[w.get("id")] = t
    node_ways = defaultdict(set)
    for wid, r in ways.items():
        for n in r:
            node_ways[n].add(wid)

    def xy(n):
        x, y = proj(float(nodes[n].get("lon")), float(nodes[n].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def junction_of(n):
        if n in jtype:
            return n
        return next((j for j in jtype if j.startswith("cluster_") and n in j[len("cluster_"):].split("_")), None)

    def heading(pts):
        d = pts[-1] - pts[0]
        return math.atan2(d[1], d[0])

    def undirected_turn(a, b):
        t = abs((a - b + math.pi) % (2 * math.pi) - math.pi)
        return math.degrees(min(t, math.pi - t))

    def stretch(r, n, length, toward):
        i = r.index(n)
        seq = r[i::-1] if toward == "end" else r[i:]
        pts, run = [xy(seq[0])], 0.0
        for m in seq[1:]:
            p = xy(m)
            run += float(np.linalg.norm(p - pts[-1]))
            pts.append(p)
            if run >= length:
                break
        return np.array(pts)

    cases = []
    for lid, r in ways.items():
        t = tags[lid]
        if t["highway"] not in LINKS or len(r) < 2:
            continue
        one_way = t.get("oneway") in ("yes", "true", "1") or (t["highway"] == "motorway_link" and t.get("oneway") != "no")
        if not one_way:
            continue
        for kind, n in (("merge", r[-1]), ("diverge", r[0])):
            j = junction_of(n)
            if j is None:
                continue
            plain = (ins[j] == 2 and outs[j] <= 1) if kind == "merge" else (ins[j] <= 1 and outs[j] == 2)
            if j == n and jtype[j] != "traffic_light" and plain:
                continue                                    # the ramp fix's own case
            link_pts = stretch(r, n, 30.0, "end" if kind == "merge" else "start")
            if len(link_pts) < 2:
                continue
            link_edges = [eid for eid in edges if lid in edge_ways[eid]
                          and edges[eid].get("to" if kind == "merge" else "from") == j]
            lying_on = defaultdict(float)
            for le in link_edges:
                for road_edge, m2 in overlap.get((le, kind), {}).items():
                    lying_on[road_edge] += m2
            if sum(lying_on.values()) < MIN_AREA_M2:
                continue
            link_head = heading(link_pts)
            roads = []
            for wid in sorted(node_ways[n] - {lid}):
                if tags[wid]["highway"] in LINKS or len(ways[wid]) < 2:
                    continue
                wr = ways[wid]
                for toward in ("end", "start"):
                    if (toward == "end" and wr.index(n) == 0) or (toward == "start" and wr.index(n) == len(wr) - 1):
                        continue
                    if undirected_turn(heading(stretch(wr, n, 30.0, toward)), link_head) < MAX_TURN_DEG:
                        roads.append(wid)
                        break
            over_ways = [w for re_ in lying_on for w in edge_ways[re_] if w in ways]
            more = set()
            for wid in roads:
                for end in (ways[wid][0], ways[wid][-1]):
                    for other in node_ways[end] - {lid, wid}:
                        if tags[other]["highway"] not in LINKS and (ways[other][0] == end or ways[other][-1] == end):
                            more.add(other)
            road_ways = list(dict.fromkeys(over_ways + roads + sorted(more)))
            if not road_ways:
                continue
            link_lanes = max(len(edges[le].findall("lane")) for le in link_edges)
            road_lanes = len(edges[max(lying_on, key=lying_on.get)].findall("lane"))
            half = HALF_LANE_M * (link_lanes + road_lanes)
            line = shapely.linestrings([xy(m) for m in r])
            s = np.append(np.arange(0.0, line.length, STEP_M), line.length)
            dist = shapely.distance(shapely.line_interpolate_point(line, s),
                                    shapely.union_all([shapely.linestrings([xy(m) for m in ways[w]]) for w in road_ways]))
            close = np.flatnonzero(dist < half)
            if not len(close):
                continue
            if kind == "merge":
                end = close[-1]
                if s[end] < line.length - 1.0:
                    continue
                start = end
                while start - 1 >= 0 and dist[start - 1] < half:
                    start -= 1
            else:
                start = close[0]
                if s[start] > 1.0:
                    continue
                end = start
                while end + 1 < len(s) and dist[end + 1] < half:
                    end += 1
            if s[end] - s[start] < MIN_RUN_M:
                continue
            reason = ("at a traffic light" if jtype[j] == "traffic_light" else "in a joined junction" if j != n
                      else f"not a plain {kind}")
            cases.append({"case": f"{kind}:{lid}:{','.join(road_ways)}:{half:.1f}", "junction": j, "reason": reason,
                          "name": t.get("name", t["highway"]), "m2": round(sum(lying_on.values()))})
    return cases


def move_links(osm_in: str, net_path: str, osm_out: str, cases: list[str]) -> list[str]:
    """Move each case's link in a copy of osm_in written to osm_out. Return a line per case."""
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
    # new nodes go above every id already in the file: a copy edited twice must not reuse an id
    state = {"next": max([NEW_NODE_ID] + [int(n) for n in nodes if n.isdigit()])}
    lines = []

    def xy(nid):
        x, y = proj(float(nodes[nid].get("lon")), float(nodes[nid].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def new_node(point):
        lon, lat = proj(point[0] - off[0], point[1] - off[1], inverse=True)
        state["next"] += 1
        nid = str(state["next"])
        el = ET.Element("node", {"id": nid, "lat": f"{lat:.7f}", "lon": f"{lon:.7f}", "version": "1"})
        osm.insert(list(osm).index(osm.findall("node")[-1]) + 1, el)
        nodes[nid] = el
        return nid

    def refs(way):
        return [nd.get("ref") for nd in ways[way].findall("nd")]

    def set_refs(way, ids):
        w = ways[way]
        for nd in w.findall("nd"):
            w.remove(nd)
        for k, nid in enumerate(ids):
            w.insert(k, ET.Element("nd", {"ref": nid}))

    used_elsewhere = {}
    for w, el in ways.items():
        for nd in el.findall("nd"):
            used_elsewhere.setdefault(nd.get("ref"), set()).add(w)

    for case in cases:
        kind, link, road_ways, half = case.split(":")
        half = float(half)
        road_ways = road_ways.split(",")
        lref = refs(link)
        pts = np.array([xy(n) for n in lref])
        seg = np.hypot(*np.diff(pts, axis=0).T)
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        line = shapely.linestrings(pts)
        road_lines = {w: shapely.linestrings(np.array([xy(n) for n in refs(w)])) for w in road_ways}
        whole_road = shapely.union_all(list(road_lines.values()))
        s = np.append(np.arange(0.0, line.length, STEP_M), line.length)
        samples = shapely.line_interpolate_point(line, s)
        dist = shapely.distance(samples, whole_road)
        close = np.flatnonzero(dist < half)
        if not len(close):
            lines.append(f"  {kind} {link}: never closer than {half} m to {road_ways}; left as it is")
            continue
        if kind == "merge":                 # the run of close points nearest the end; P just before it
            end = close[-1]
            start = end
            while start - 1 >= 0 and dist[start - 1] < half:
                start -= 1
            k = max(start - 1, 0)
        else:                               # the run nearest the start; P just after it
            start = close[0]
            end = start
            while end + 1 < len(s) and dist[end + 1] < half:
                end += 1
            k = min(end + 1, len(s) - 1)
        sp = s[k]
        p = np.array(samples[k].coords[0])
        gap = float(dist[k])
        length = min(max(FACTOR * gap, MIN_M), MAX_M)
        road = min(road_ways, key=lambda w: shapely.distance(road_lines[w], shapely.points(p)))
        road_line = road_lines[road]
        # which way along the road the link travels at P
        a = np.array(shapely.line_interpolate_point(line, max(sp - 1, 0)).coords[0])
        b = np.array(shapely.line_interpolate_point(line, min(sp + 1, line.length)).coords[0])
        sr = shapely.line_locate_point(road_line, shapely.points(p))
        ra = np.array(shapely.line_interpolate_point(road_line, max(sr - 1, 0)).coords[0])
        rb = np.array(shapely.line_interpolate_point(road_line, min(sr + 1, road_line.length)).coords[0])
        sign = 1.0 if np.dot(b - a, rb - ra) >= 0 else -1.0
        sq = sr + (sign if kind == "merge" else -sign) * length
        sq = min(max(sq, 0.0), road_line.length)
        # Q on the road way: one of its nodes when one is near, else a new node between two
        rref = refs(road)
        rcum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(np.array([xy(n) for n in rref]), axis=0).T))])
        nearest = int(np.argmin(np.abs(rcum - sq)))
        if abs(rcum[nearest] - sq) <= SNAP_M:
            qid = rref[nearest]
        else:
            q = np.array(shapely.line_interpolate_point(road_line, sq).coords[0])
            at = int(np.searchsorted(rcum, sq))
            qid = new_node(q)
            set_refs(road, rref[:at] + [qid] + rref[at:])
        # the link cut at P and joined at Q
        pid = new_node(p)
        if kind == "merge":
            keep = [n for n, c in zip(lref, cum) if c < sp - 0.1]
            dropped = [n for n, c in zip(lref, cum) if c >= sp - 0.1]
            set_refs(link, keep + [pid, qid])
        else:
            keep = [n for n, c in zip(lref, cum) if c > sp + 0.1]
            dropped = [n for n, c in zip(lref, cum) if c <= sp + 0.1]
            set_refs(link, [qid, pid] + keep)
        shared = [n for n in dropped if len(used_elsewhere.get(n, ())) > 1]
        lines.append(f"  {kind} {link} on {road}: lanes lay on each other from {s[start]:.0f} to {s[end]:.0f} m of "
                     f"{line.length:.0f} m; cut at {sp:.0f} m, {gap:.1f} m from the road (needs {half:.1f}); "
                     f"joined {length:.0f} m {'on' if kind == 'merge' else 'back'} at node {qid}"
                     + (f"; nodes still used by other ways: {shared}" if shared else ""))
    tree.write(osm_out, encoding="utf-8", xml_declaration=True)
    return lines
