"""
File: generation/roadrunner/osm_info.py

Purpose:
- OSM's traffic information put back on a SUMO network made from RoadRunner's
  .xodr. From the development checks' rr_osm_2610311/scripts/osm_attach.py.

RoadRunner's OpenStreetMap import keeps the roads' shapes, lanes and heights, but not the names, speed limits,
road classes, traffic signals or turn restrictions. Each .xodr road is matched to the OSM way it was drawn
along: the way nearest to most of the points of its reference line (every 1 m, within 5 m). netconvert patch
files are written:
- <prefix>.edg.xml: per SUMO edge, its way's name, speed limit (maxspeed, else SUMO's default for the road
  class) and priority (SUMO's OSM type map); the way id is kept as the parameter osmWay. netconvert refuses an
  empty name, so a way without one keeps RoadRunner's ("Road 12").
- <prefix>.nod.xml: junctions with traffic lights. An OSM traffic_signals node at an OSM intersection (a node
  of two or more ways) marks the .xodr junction nearest to it (within 5 m); one on a single way marks the
  junction at most 25 m ahead on the lanes it lies on (netconvert's tls.guess-signals.dist).
- <prefix>.con.xml: turn restrictions, at the .xodr junction nearest to the via node (within 5 m). The 'from'
  edge is the one into that junction pointing most nearly the way the 'from' way enters the via node, the
  'to' edge the one out of it pointing most nearly the way the 'to' way leaves it. no_*: the turn from the
  one to the other is removed; only_*: the other turns from the 'from' edge are removed. Restrictions with a
  via way are not applied.
Counts and anything not applied go to <prefix>.json.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from xml.sax.saxutils import quoteattr

import numpy as np
import pyproj
import shapely

from .xodr_lanes import reference

MATCH_M = 5.0
SIGNAL_BEFORE_M = 25.0


def speed_of(text):
    """OSM maxspeed in m/s: '25 mph', '40', '50 km/h'; None for anything else."""
    m = re.fullmatch(r"\s*([0-9.]+)\s*(mph|km/h|kmh|kph)?\s*", text or "")
    if not m:
        return None
    return float(m.group(1)) * (0.44704 if m.group(2) == "mph" else 1 / 3.6)


def edge_road(edge_id):
    return edge_id.lstrip("-").split("#")[0]


def osm_patches(osm_path: str, xodr_path: str, net_path: str, prefix: str, typemap: str) -> dict:
    """Write <prefix>.edg.xml, .nod.xml, .con.xml and .json for the network net_path made from xodr_path
    (whose geoReference places it on the OSM's ground); returns the counts."""
    types = {t.get("id"): t for t in ET.parse(typemap).getroot().findall("type")}
    xodr = ET.parse(xodr_path).getroot()
    to_xy = pyproj.Transformer.from_crs("EPSG:4326", xodr.find("header/geoReference").text.strip(), always_xy=True)

    osm = ET.parse(osm_path).getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ids = list(nodes)
    xs, ys = to_xy.transform([float(nodes[i].get("lon")) for i in ids], [float(nodes[i].get("lat")) for i in ids])
    pos = dict(zip(ids, zip(xs, ys)))
    ways = {}
    for w in osm.findall("way"):
        tags = {t.get("k"): t.get("v") for t in w.findall("tag")}
        if "highway" in tags:
            ways[w.get("id")] = (tags, [n.get("ref") for n in w.findall("nd")])
    way_ids = list(ways)
    way_lines = np.array([shapely.LineString([pos[n] for n in ways[w][1]]) for w in way_ids])
    tree = shapely.STRtree(way_lines)

    # each .xodr road outside junctions -> the OSM way along most of its reference line
    road_way, report = {}, Counter()
    for road in xodr.findall("road"):
        if road.get("junction", "-1") != "-1":
            continue
        length = float(road.get("length"))
        s = np.append(np.arange(0.0, length, 1.0), length)
        x, y, _ = reference(road, s)
        pts = shapely.points(np.column_stack([x, y]))
        ip, iw = tree.query_nearest(pts, max_distance=MATCH_M)
        if not len(iw):
            report["roads without a way within 5 m"] += 1
            continue
        votes = Counter(iw.tolist())
        best, n = votes.most_common(1)[0]
        road_way[road.get("id")] = way_ids[best]
        report["roads matched"] += 1
        if n < 0.8 * len(s):
            report["roads with under 80 % of points on their way"] += 1

    net = ET.parse(net_path).getroot()
    edges = [e for e in net.findall("edge") if e.get("function") != "internal"]
    junctions = {j.get("id"): j for j in net.findall("junction") if j.get("type") != "internal"}

    # edges: name, speed, priority, way id
    with open(prefix + ".edg.xml", "w", encoding="utf-8") as f:
        f.write("<edges>\n")
        for e in edges:
            way = road_way.get(edge_road(e.get("id")))
            if way is None:
                report["edges without a way"] += 1
                continue
            tags = ways[way][0]
            t = types.get("highway." + tags["highway"])
            speed = speed_of(tags.get("maxspeed")) or (float(t.get("speed")) if t is not None else None)
            attrs = f' priority="{t.get("priority")}"' if t is not None else ""
            attrs += f' speed="{speed:.2f}"' if speed else ""
            attrs += f" name={quoteattr(tags['name'])}" if tags.get("name") else ""
            f.write(f'    <edge id="{e.get("id")}"{attrs}>\n        <param key="osmWay" value="{way}"/>\n    </edge>\n')
            report["edges given OSM values"] += 1
            report["edges with maxspeed"] += speed_of(tags.get("maxspeed")) is not None
            report["edges with a name"] += bool(tags.get("name"))
        f.write("</edges>\n")

    # outlines of the junctions that are .xodr junctions (not the nodes netconvert adds inside roads)
    xodr_junctions = {j.get("id") for j in xodr.findall("junction")}
    jpoly = {jid: shapely.Polygon([[float(v) for v in p.split(",")[:2]] for p in j.get("shape").split()])
             for jid, j in junctions.items() if jid in xodr_junctions}
    jids = list(jpoly)
    jtree = shapely.STRtree([jpoly[j] for j in jids])

    def junction_near(xy):
        """The .xodr junction nearest to a point, within MATCH_M, or None."""
        hit = jtree.query_nearest(shapely.Point(xy), max_distance=MATCH_M)
        return jids[hit[0]] if len(hit) else None

    # traffic lights: at an OSM intersection (a node of two or more ways) the junction there; on a single way
    # the junction at most 25 m ahead on the lanes it lies on (a signal at a crossing with a road that is not
    # in the extract, or at a mid-block crossing, finds none)
    uses = Counter(n for _, nds in ways.values() for n in set(nds))
    signals = [i for i, n in nodes.items()
               if any(t.get("k") == "highway" and t.get("v") == "traffic_signals" for t in n.findall("tag"))]
    tls = set()
    edge_to = {e.get("id"): e.get("to") for e in edges}
    lane_lines = [(e.get("id"), shapely.LineString([[float(v) for v in p.split(",")[:2]] for p in ln.get("shape").split()]))
                  for e in edges for ln in e.findall("lane")]
    ltree = shapely.STRtree([line for _, line in lane_lines])
    for i in signals:
        p = shapely.Point(pos[i])
        if uses[i] >= 2:
            j = junction_near(pos[i])
            if j:
                tls.add(j)
            report["signals at an OSM intersection" + ("" if j else " with no junction within 5 m")] += 1
            continue
        ahead = set()
        for k in ltree.query(p, predicate="dwithin", distance=MATCH_M):
            eid, line = lane_lines[k]
            if line.length - line.project(p) <= SIGNAL_BEFORE_M and edge_to[eid] in jpoly:
                ahead.add(edge_to[eid])
        tls.update(ahead)
        report["signals on a way, junction at most 25 m ahead" if ahead else "signals on a way, no junction ahead (not placed)"] += 1
    with open(prefix + ".nod.xml", "w", encoding="utf-8") as f:
        f.write("<nodes>\n")
        for jid in sorted(tls):
            f.write(f'    <node id="{jid}" type="traffic_light"/>\n')
        f.write("</nodes>\n")
    report["junctions with traffic lights"] = len(tls)

    # turn restrictions. OSM mappers often split a way just before a junction, so the 'from' and 'to' ways can
    # be a few metres long and lie inside RoadRunner's junction; the SUMO edges are therefore picked by
    # direction: the edge into the junction whose last 3 m point most nearly the way the 'from' way enters
    # the via node, and the edge out of it whose first 3 m point most nearly the way the 'to' way leaves it
    # (each within 45 degrees).
    by_from = defaultdict(list)
    for c in net.findall("connection"):
        if not c.get("from").startswith(":"):
            by_from[c.get("from")].append(c)
    lane0 = {eid: line for eid, line in lane_lines[::-1]}  # any lane of the edge will do; this keeps lane 0

    def heading(a, b):
        return np.arctan2(b[1] - a[1], b[0] - a[0])

    def way_heading(way, via, leaving):
        """Direction of the way at the via node, walking at least 3 m along it: into the node, or out of it."""
        nds = ways[way][1] if way in ways else []
        if via not in (nds[:1] + nds[-1:]):
            return None
        seq = nds[::-1] if nds[0] == via else nds  # seq ends at the via node
        far = next((n for n in reversed(seq[:-1]) if np.hypot(*np.subtract(pos[n], pos[via])) >= 3.0), seq[0])
        return heading(pos[via], pos[far]) if leaving else heading(pos[far], pos[via])

    def best_edge(candidates, want, at_end):
        best, best_d = None, np.radians(45)
        for eid in candidates:
            line = lane0[eid]
            a, b = (line.interpolate(max(line.length - 3.0, 0.0)), line.interpolate(line.length)) if at_end else \
                   (line.interpolate(0.0), line.interpolate(min(3.0, line.length)))
            d = abs((heading((a.x, a.y), (b.x, b.y)) - want + np.pi) % (2 * np.pi) - np.pi)
            if d < best_d:
                best, best_d = eid, d
        return best

    deletes = set()
    for rel in osm.findall("relation"):
        tags = {t.get("k"): t.get("v") for t in rel.findall("tag")}
        kind = tags.get("restriction", "")
        members = defaultdict(list)
        for m in rel.findall("member"):
            members[(m.get("role"), m.get("type"))].append(m.get("ref"))
        if not (kind.startswith("no_") or kind.startswith("only_")):
            report["restrictions of other kinds"] += 1
            continue
        if not members[("via", "node")]:
            report["restrictions with a via way (not applied)"] += 1
            continue
        via = members[("via", "node")][0]
        frm, to = members[("from", "way")], members[("to", "way")]
        j = junction_near(pos[via]) if via in pos else None
        if j is None or not frm or not to:
            report["restrictions with no junction within 5 m of the via node"] += 1
            continue
        h_in, h_out = way_heading(frm[0], via, False), way_heading(to[0], via, True)
        f_edge = best_edge([e.get("id") for e in edges if e.get("to") == j], h_in, True) if h_in is not None else None
        t_edge = best_edge([e.get("id") for e in edges if e.get("from") == j], h_out, False) if h_out is not None else None
        if f_edge is None or t_edge is None:
            report["restrictions whose ways have no edge in that direction at the junction"] += 1
            continue
        if kind.startswith("no_"):
            hits = [c for c in by_from[f_edge] if c.get("to") == t_edge]
        else:
            hits = [c for c in by_from[f_edge] if c.get("to") != t_edge]
        deletes.update((c.get("from"), c.get("to")) for c in hits)
        report["restrictions applied" if hits else "restrictions with no such turn in the network"] += 1
    with open(prefix + ".con.xml", "w", encoding="utf-8") as f:
        f.write("<connections>\n")
        for a, b in sorted(deletes):
            f.write(f'    <delete from="{a}" to="{b}"/>\n')
        f.write("</connections>\n")
    report["edge pairs whose turns are removed"] = len(deletes)

    with open(prefix + ".json", "w", encoding="utf-8") as f:
        json.dump(dict(report), f, indent=1)
    return dict(report)
