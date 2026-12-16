"""
File: generation/network_fixes/heights.py

Purpose:
- Step 5 of the network fixes (fix_for_3d): bridges raised above the roads
  they cross and tunnels lowered below the roads crossing over them, planned
  on the SUMO network itself and written into the OSM copy as ele tags, which
  the conversion reads with --osm.elevation. The z goes into the .net.xml's
  shapes, and the .xodr written in the same run inherits it.

Why on the network:
- A SUMO junction has one height, so the height change between two junctions
  all happens on the road between their borders. Planned along the OSM ways,
  up to 4 m landed on a 12 m road between two big junctions near a bridge, a
  35 % slope. Here distance is measured only along the roads between junction
  borders - a junction costs nothing to cross and is flat at its height - so a
  slope of at most 1.5 x height / RAMP_M (6 % for 6 m over 150 m) lands on the
  roads themselves. Measured on College Park's major roads: steepest road 6.8 %,
  steepest junction path 5.0 %, 45 of 47 bridge crossings 5.5 m or more apart.

What:
- A raised bridge is an OSM way tagged bridge with a layer above a road of the
  file it crosses at more than CROSSING_DEG, raised LAYER_M a layer. A lowered
  tunnel is its mirror: a way tagged tunnel (layer -1 unless given) crossed by
  a road of a higher layer, lowered LAYER_M a layer. The points of plain roads
  lying on either are its height; the points of a road passing under the
  bridge (over the tunnel) where it lies under it - within ANCHOR_M of the
  crossing and the bridge's width and FOOT_M more from its line - are held on
  the ground; between them the height follows a smoothstep over RAMP_M of road.
- Each OSM node then gets an ele: a junction's member nodes its junction's
  height (and so does any node inside a junction's area, or the junction would
  not be flat and netconvert would join it differently - unless the node's way
  is a road of the network that does not reach that junction, passing under or
  over it), a node along a road the height at its place on that road.

Measured on Arlington, Virginia (Rosslyn to the Pentagon), which has what
College Park does not - interchanges three levels high and tunnels:
- Without tunnels lowered, I-66 under Rosslyn and the K Street, E Street and
  Potomac Freeway tunnels lay flat on the streets above them.
- Held on the ground 40 m either side of the crossing, a ramp climbing to its
  own bridge just after passing under another rose 12 m in 6 m (I-66 to the
  Whitehurst Freeway); held only under the bridge, 6.5 m in 8 m.
- With every node inside a junction's area at its height, a road passing under
  a raised junction rose 6 m at its one node there (Arlington Boulevard).
"""

from __future__ import annotations

import heapq
import math
import xml.etree.ElementTree as ET
from collections import defaultdict

LAYER_M, RAMP_M, CROSSING_DEG, ON_BRIDGE_M, STEP_M = 6.0, 150.0, 30.0, 4.0, 5.0
# A road passing under a raised bridge stays on the ground where it lies under it: within ANCHOR_M of the
# crossing and the bridge's width and FOOT_M more from the bridge's line.
ANCHOR_M, FOOT_M = 40.0, 5.0


def plan_heights(osm_in: str, net_path: str, joins_path: str, osm_out: str) -> list[str]:
    """Write osm_in with bridge and tunnel heights to osm_out, planned on net_path (converted flat from
    osm_in, with its .joins.nod.xml). Return the report lines."""
    import numpy as np
    import pyproj
    import shapely

    net = ET.parse(net_path).getroot()
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    tree = ET.parse(osm_in)
    osm = tree.getroot()
    node_el = {n.get("id"): n for n in osm.findall("node")}

    def xy(nid):
        n = node_el[nid]
        x, y = proj(float(n.get("lon")), float(n.get("lat")))
        return x + off[0], y + off[1]

    def tags(el):
        return {t.get("k"): t.get("v") for t in el.findall("tag")}

    # --- raised bridge ways and lowered tunnel ways, by the OSM rule
    roads = {}
    for w in osm.findall("way"):
        t = tags(w)
        if "highway" not in t:
            continue
        refs = [nd.get("ref") for nd in w.findall("nd") if nd.get("ref") in node_el]
        if len(refs) < 2:
            continue
        bridge = t.get("bridge") not in (None, "no")
        tunnel = t.get("tunnel") not in (None, "no", "building_passage")
        default = 1 if bridge else -1 if tunnel else 0
        try:
            layer = int(t.get("layer", default))
        except ValueError:
            layer = default
        roads[w.get("id")] = (refs, layer, bridge, tunnel)
    lines = {w: shapely.linestrings([xy(n) for n in r[0]]) for w, r in roads.items()}
    ids = list(lines)
    strtree = shapely.STRtree([lines[w] for w in ids])

    def heading(line, p):
        d = shapely.line_locate_point(line, p)
        a, b = (shapely.line_interpolate_point(line, v) for v in (max(d - 1, 0), min(d + 1, line.length)))
        return math.atan2(b.y - a.y, b.x - a.x)

    def crossings(w, layer_ok):
        """(other way, point) where w crosses a road whose layer layer_ok accepts, sharing no node with it."""
        for k in strtree.query(lines[w], predicate="crosses"):
            o = ids[k]
            if not layer_ok(roads[o][1]) or set(roads[o][0]) & set(roads[w][0]):
                continue
            hit = shapely.intersection(lines[w], lines[o])
            for p in ([hit] if hit.geom_type == "Point" else [g for g in getattr(hit, "geoms", []) if g.geom_type == "Point"]):
                a = abs((heading(lines[w], p) - heading(lines[o], p) + math.pi) % (2 * math.pi) - math.pi)
                if min(a, math.pi - a) > math.radians(CROSSING_DEG):
                    yield o, p

    level = {}                                   # way -> its height: a raised bridge's above 0, a tunnel's below
    crossed = []                                 # (the road crossed, crossing point, bridge or tunnel)
    for w, (refs, layer, bridge, tunnel) in roads.items():
        if bridge and layer > 0:
            for o, p in crossings(w, lambda o_layer: o_layer < layer):
                level[w] = max(level.get(w, 0.0), LAYER_M * (layer - max(roads[o][1], 0)))
                crossed.append((o, p, w))
        elif tunnel and layer < 0:
            for o, p in crossings(w, lambda o_layer: o_layer > layer):
                level[w] = min(level.get(w, 0.0), LAYER_M * (layer - min(roads[o][1], 0)))
                crossed.append((o, p, w))

    # --- the SUMO road network: samples along each plain road, junctions as zero-length points
    members = defaultdict(list)                 # junction id -> OSM nodes
    for j in ET.parse(joins_path).getroot().findall("join"):
        nodes = j.get("nodes").split()
        members["cluster_" + "_".join(nodes)] = nodes
    junction_ids = {j.get("id") for j in net.findall("junction") if j.get("type") != "internal"}
    for jid in list(junction_ids):
        if jid.startswith("cluster_") and jid not in members:      # a long name netconvert shortened
            stem = jid[:jid.index("_#")] if "_#" in jid else jid
            for name, nodes in list(members.items()):
                if name.startswith(stem):
                    members[jid] = nodes
        elif not jid.startswith("cluster_"):
            members[jid] = [jid]

    graph = defaultdict(list)
    edge_samples = {}                            # edge -> (line, [sample keys], [s], edge)
    for e in net.findall("edge"):
        if e.get("function") == "internal":
            continue
        lane = e.find("lane")
        pts = np.array([tuple(map(float, p.split(",")[:2])) for p in lane.get("shape").split()])
        line = shapely.linestrings(pts)
        s = np.append(np.arange(0.0, line.length, STEP_M), line.length)
        keys = [(e.get("id"), k) for k in range(len(s))]
        edge_samples[e.get("id")] = (line, keys, s, e)
        for k in range(len(s) - 1):
            d = s[k + 1] - s[k]
            graph[keys[k]].append((keys[k + 1], d))
            graph[keys[k + 1]].append((keys[k], d))
        for key, j in ((keys[0], e.get("from")), (keys[-1], e.get("to"))):
            graph[key].append((("J", j), 0.0))
            graph[("J", j)].append((key, 0.0))

    def origin_of(e):
        return {w for lane in e.findall("lane") for p in lane.findall("param") if p.get("key") == "origId"
                for w in p.get("value").split()}

    def sample_points(line, s):
        return np.array([shapely.line_interpolate_point(line, v).coords[0] for v in s])

    def spread(sources):
        """Distance along the roads from the nearest source, up to RAMP_M."""
        best = {k: 0.0 for k in sources}
        heap = [(0.0, k) for k in sources]
        heapq.heapify(heap)
        while heap:
            d, key = heapq.heappop(heap)
            if d > best.get(key, math.inf):
                continue
            for nxt, step in graph[key]:
                nd = d + step
                if nd <= RAMP_M and nd < best.get(nxt, math.inf):
                    best[nxt] = nd
                    heapq.heappush(heap, (nd, nxt))
        return best

    way_edges, way_junctions, way_lanes = defaultdict(list), defaultdict(set), defaultdict(int)
    for eid, (line, keys, s, e) in edge_samples.items():
        for w in origin_of(e):
            way_edges[w].append(eid)
            way_junctions[w] |= {e.get("from"), e.get("to")}
            way_lanes[w] = max(way_lanes[w], len(e.findall("lane")))

    # the bridges and tunnels: the points of roads lying on a raised bridge or lowered tunnel way, by height
    level_sources = {}
    for h in sorted(set(level.values())):
        level_ways = {w for w, hh in level.items() if hh == h}
        sources = set()
        for eid, (line, keys, s, e) in edge_samples.items():
            if not origin_of(e) & level_ways:
                continue
            # the whole width of the road may lie on the bridge, not only its rightmost lane
            reach = ON_BRIDGE_M + len(e.findall("lane")) * 1.6
            zone = shapely.union_all([shapely.buffer(lines[w], reach) for w in origin_of(e) & level_ways])
            on = shapely.contains_xy(zone, *sample_points(line, s).T)
            sources |= {k for k, flag in zip(keys, on) if flag}
        level_sources[h] = sources
    on_a_level = set().union(*level_sources.values()) if level_sources else set()

    # the ground: a road passing under a raised bridge (over a lowered tunnel) where it lies under it - unless
    # that point is itself on a bridge or in a tunnel, where a road goes over one thing and under another
    anchors = set()
    for o, p, w in crossed:
        foot = ON_BRIDGE_M + way_lanes[w] * 1.6 + FOOT_M
        for eid, (line, keys, s, e) in edge_samples.items():
            if o in origin_of(e) and shapely.distance(line, p) < ANCHOR_M:
                pts = shapely.points(sample_points(line, s))
                near = (shapely.distance(pts, p) < ANCHOR_M) & (shapely.distance(pts, lines[w]) < foot)
                anchors |= {k for k, flag in zip(keys, near) if flag and k not in on_a_level}
    ground = spread(anchors)

    up, down = defaultdict(float), defaultdict(float)
    for h, sources in level_sources.items():
        best = spread(sources)
        for key, d in best.items():
            if key in anchors:
                continue
            t = 1.0 - d / RAMP_M
            if d > 0 and key in ground and ground[key] + d < RAMP_M:   # the ground comes first: meet it there
                t = ground[key] / (ground[key] + d)
            if h > 0:
                up[key] = max(up[key], h * t * t * (3 - 2 * t))
            else:
                down[key] = min(down[key], h * t * t * (3 - 2 * t))
    height = {k: up.get(k, 0.0) + down.get(k, 0.0) for k in set(up) | set(down)}

    # --- each OSM node its height: a junction member its junction's, a road node its place on the road
    node_height = {}
    for jid in junction_ids:
        for n in members.get(jid, []):
            if n in node_el:        # a junction netconvert's ramp guessing made has no OSM node
                node_height[n] = height.get(("J", jid), 0.0)
    shapes, shape_ids = [], []
    for j in net.findall("junction"):
        if j.get("type") != "internal" and j.get("shape"):
            pts = [tuple(map(float, q.split(",")[:2])) for q in j.get("shape").split()]
            if len(pts) >= 3:
                shapes.append(shapely.buffer(shapely.polygons(pts), 0.5))
                shape_ids.append(j.get("id"))
    shape_tree = shapely.STRtree(shapes)
    for w, (refs, *_) in roads.items():
        for n in refs:
            if n in node_height:
                continue
            # a road of the network that does not reach the junction passes under or over it
            hits = [shape_ids[k] for k in shape_tree.query(shapely.points(xy(n)), predicate="intersects")
                    if not way_edges.get(w) or shape_ids[k] in way_junctions[w]]
            if hits:
                node_height[n] = max((height.get(("J", j), 0.0) for j in hits), key=abs)
    for w, (refs, *_) in roads.items():
        for n in refs:
            if n in node_height or not way_edges.get(w):
                continue
            p = shapely.points(xy(n))
            eid = min(way_edges[w], key=lambda x: shapely.distance(edge_samples[x][0], p))
            line, keys, s, _ = edge_samples[eid]
            node_height[n] = float(np.interp(shapely.line_locate_point(line, p), s, [height.get(k, 0.0) for k in keys]))

    written = 0
    for n, h in node_height.items():
        for t in node_el[n].findall("tag"):
            if t.get("k") == "ele":
                node_el[n].remove(t)
        if abs(h) > 0.005:
            ET.SubElement(node_el[n], "tag", {"k": "ele", "v": f"{h:.2f}"})
            written += 1
    tree.write(osm_out, encoding="utf-8", xml_declaration=True)
    bridges = [w for w, h in level.items() if h > 0]
    under = sum(1 for _, _, w in crossed if level[w] > 0)
    return [f"  Raised bridges: {len(bridges)}, crossing over {under} roads; lowered tunnels: "
            f"{len(level) - len(bridges)}, under {len(crossed) - under} roads; OSM nodes given a height: "
            f"{written}, the highest {max(node_height.values(), default=0):.1f} m, the lowest "
            f"{min(node_height.values(), default=0):.1f} m"]
