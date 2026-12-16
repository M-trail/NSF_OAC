"""
File: generation/network_fixes/accel_lanes.py

Purpose:
- Step 6 of the network fixes (fix_for_3d): the acceleration lanes netconvert
  guesses (ramps.guess) are written into the OSM copy, so that where each one
  ends is an OSM node and the merge rule (step 8) can give it a way on.

Why:
- ramps.guess adds lanes to the road an on-ramp joins, from the merge node A
  to a node B it makes about 100 m on ("<edge>-AddedOnRampEdge"), and the
  added lane ends at B with nowhere to go - a square end in 3D. A connection
  file cannot give it a way on: the cut piece does not exist yet when
  netconvert reads connections ("The connection-source edge ... is not
  known"). Reading the finished network again with the connections does not
  work either: on College Park a re-read alone moved 633 lanes.

What:
- The way holding A is cut at A, the way holding B at a new node Q where B
  was, and every piece in between gets that many more lanes. ramps.guess then
  finds enough lanes and adds none; Q is where the extra lanes end.
- A way keeps its id on its first piece (so the roads upstream keep theirs).
  Per-lane tags (turn:lanes and the like) stay only on the piece that ends
  where the way ended, and never on a piece with the extra lanes. Turn
  restrictions naming a cut way are pointed at the piece touching their via
  node.
- netconvert lays lanes written in the OSM around the way's line, while
  ramps.guess moves the line right by half a lane per added lane so the old
  lanes stay in place. Where a piece comes out more than LIMIT_M from where
  ramps.guess had it, an edge patch moves its line by that much. Measured on
  College Park: 12 lanes on 11 roads written in, 4 of them patched, and every
  lane of the network then within 0.3 m of where it was.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .osm_import import import_edges, node_usage

SNAP_M = 0.5          # use an existing node of the way this close to B instead of a new one
LIMIT_M = 0.3         # a piece further than this from ramps.guess's place is moved there


def write_accel_lanes(net_path: str, osm_in: str, osm_out: str) -> tuple[list[tuple], list[str]]:
    """Write osm_in with net_path's guessed acceleration lanes into osm_out.

    Returns ([(acceleration edge, lanes added, Q, [piece way ids])], report lines).
    """
    import numpy as np
    import pyproj
    import shapely

    net = ET.parse(net_path).getroot()
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    junctions = {j.get("id"): j for j in net.findall("junction")}
    tree = ET.parse(osm_in)
    osm = tree.getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways = {w.get("id"): w for w in osm.findall("way")}
    relations = osm.findall("relation")
    state = {"node": max(int(n) for n in nodes if n.isdigit()) + 1,
             "way": max(int(w) for w in ways if w.isdigit()) + 1}
    lines = []

    def xy(nid):
        x, y = proj(float(nodes[nid].get("lon")), float(nodes[nid].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def ele(nid):
        return next((float(t.get("v")) for t in nodes[nid].findall("tag") if t.get("k") == "ele"), None)

    def new_node(p, z):
        lon, lat = proj(p[0] - off[0], p[1] - off[1], inverse=True)
        nid = str(state["node"])
        state["node"] += 1
        el = ET.Element("node", {"id": nid, "lat": f"{lat:.7f}", "lon": f"{lon:.7f}", "version": "1"})
        if z is not None:
            ET.SubElement(el, "tag", {"k": "ele", "v": f"{z:.2f}"})
        osm.insert(list(osm).index(osm.findall("node")[-1]) + 1, el)
        nodes[nid] = el
        return nid

    def refs(w):
        return [nd.get("ref") for nd in w.findall("nd")]

    def tag(w, k):
        return next((t.get("v") for t in w.findall("tag") if t.get("k") == k), None)

    def one_way(w):
        return tag(w, "oneway") in ("yes", "true", "1") or (tag(w, "highway") in ("motorway", "motorway_link")
                                                            and tag(w, "oneway") != "no")

    def origin_ways(edge):
        out = []
        for p in edge.iter("param"):
            if p.get("key") == "origId":
                out += [w for w in p.get("value").split() if w not in out]
        return out

    parts_of = {}         # original way id -> the ways it has been cut into so far

    def cut(wid, pieces_nodes, extra_lanes_on, lanes_now, added):
        """Replace way wid by pieces (lists of node ids, in order); return the piece way ids."""
        w = ways[wid]
        orig = refs(w)
        ids = []
        for k in range(len(pieces_nodes)):
            if k == 0:
                ids.append(wid)
            else:
                ids.append(str(state["way"]))
                state["way"] += 1
        for parts in parts_of.values():
            if wid in parts:
                parts += [i for i in ids if i not in parts]
        parts_of.setdefault(wid, [wid])
        parts_of[wid] += [i for i in ids if i not in parts_of[wid]]
        pos = list(osm).index(w)
        osm.remove(w)
        for k, (pid, nds) in enumerate(zip(ids, pieces_nodes)):
            el = ET.Element("way", {"id": pid, "version": "1"})
            for n in nds:
                ET.SubElement(el, "nd", {"ref": n})
            ends_where_way_ended = nds[-1] == orig[-1]
            for t in w.findall("tag"):
                per_lane = t.get("k").startswith("turn:lanes") or "|" in t.get("v", "")
                if per_lane and (not ends_where_way_ended or k in extra_lanes_on):
                    continue
                ET.SubElement(el, "tag", {"k": t.get("k"), "v": t.get("v")})
            if k in extra_lanes_on:
                for t in el.findall("tag"):
                    if t.get("k") == "lanes":
                        el.remove(t)
                ET.SubElement(el, "tag", {"k": "lanes", "v": str(lanes_now + added)})
            osm.insert(pos + k, el)
            ways[pid] = el
        for rel in relations:
            members = rel.findall("member")
            via = next((m.get("ref") for m in members if m.get("role") == "via" and m.get("type") == "node"), None)
            for m in members:
                if m.get("type") == "way" and m.get("ref") == wid and m.get("role") in ("from", "to"):
                    hit = [pid for pid, nds in zip(ids, pieces_nodes) if via in (nds[0], nds[-1])]
                    if hit:
                        m.set("ref", hit[0])
        return ids

    pieces = []
    for eid in sorted(e for e in edges if e.endswith("-AddedOnRampEdge")):
        base = eid[: -len("-AddedOnRampEdge")]
        acc, cont = edges[eid], edges[base]
        added = len(acc.findall("lane")) - len(cont.findall("lane"))
        a_id = acc.get("from")
        b = np.array([float(junctions[acc.get("to")].get("x")), float(junctions[acc.get("to")].get("y"))])
        chain_ids = []
        for w in origin_ways(acc) + origin_ways(cont):
            for part in parts_of.get(w, [w]):
                if part not in chain_ids:
                    chain_ids.append(part)
        if added <= 0:              # ramps.guess cut the road here but added no lane: nothing to write in
            continue
        w0 = next((w for w in chain_ids if w in ways and a_id in refs(ways[w])[:-1]), None)
        if w0 is None or not one_way(ways[w0]):
            lines.append(f"  {eid}: no one-way OSM way leaving its merge node; left to ramps.guess")
            continue
        # walk from A along the ways until the point nearest B
        walk = []
        wid, start = w0, refs(ways[w0]).index(a_id)
        best = (np.inf, None)
        seen = set()
        while wid and wid not in seen:
            seen.add(wid)
            r = refs(ways[wid])
            pts = np.array([xy(n) for n in r[start:]])
            line = shapely.linestrings(pts) if len(pts) > 1 else None
            if line is not None:
                d = float(shapely.distance(line, shapely.points(*b)))
                if d < best[0]:
                    best = (d, wid)
            walk.append((wid, start))
            if best[1] == wid and best[0] < 1.0:
                break
            last = r[-1]
            nxt = [w for w in chain_ids if w in ways and w not in seen and refs(ways[w])[0] == last]
            wid, start = (nxt[0], 0) if nxt else (None, 0)
        if best[1] is None or best[0] > 1.0:
            lines.append(f"  {eid}: where it ends is not on the OSM ways from its merge node; left to ramps.guess")
            continue
        # Q on the last way of the walk
        qwid, qstart = walk[-1]
        r = refs(ways[qwid])
        pts = np.array([xy(n) for n in r[qstart:]])
        line = shapely.linestrings(pts)
        s = float(shapely.line_locate_point(line, shapely.points(*b)))
        cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))])
        near = int(np.argmin(np.abs(cum - s)))
        if abs(cum[near] - s) <= SNAP_M and 0 < near < len(pts) - 1:
            qi = qstart + near
        else:
            k = int(np.searchsorted(cum, s))
            if k <= 0 or k >= len(pts):
                lines.append(f"  {eid}: its end would fall at an end of way {qwid}; left to ramps.guess")
                continue
            z0, z1 = ele(r[qstart + k - 1]), ele(r[qstart + k])
            z = None if z0 is None and z1 is None else \
                (z0 or 0.0) + ((z1 or 0.0) - (z0 or 0.0)) * (s - cum[k - 1]) / max(cum[k] - cum[k - 1], 1e-9)
            q = new_node(np.array(shapely.line_interpolate_point(line, s).coords[0]), z)
            r = r[: qstart + k] + [q] + r[qstart + k:]
            for nd in ways[qwid].findall("nd"):
                ways[qwid].remove(nd)
            for i, n in enumerate(r):
                ways[qwid].insert(i, ET.Element("nd", {"ref": n}))
            qi = qstart + k
        q_id = r[qi]
        lanes_tag = tag(ways[w0], "lanes")
        lanes_now = int(lanes_tag) if (lanes_tag or "").isdigit() else len(cont.findall("lane"))
        accel_pieces = []
        for wid, start in walk:
            rr = refs(ways[wid])
            end = qi if wid == qwid else len(rr) - 1
            parts, extra = [], set()
            if start > 0:
                parts.append(rr[: start + 1])
            extra.add(len(parts))
            parts.append(rr[start: end + 1])
            if end < len(rr) - 1:
                parts.append(rr[end:])
            ids = cut(wid, parts, extra, lanes_now, added)
            accel_pieces += [ids[k] for k in sorted(extra)]
        pieces.append((eid, added, q_id, accel_pieces))
        lines.append(f"  {eid}: +{added} lane(s) from node {a_id} to node {q_id}, on way(s) {' '.join(accel_pieces)}")
    tree.write(osm_out, encoding="utf-8", xml_declaration=True)
    return pieces, lines


def place_like_ramps_guess(first_net: str, second_net: str, osm_path: str, pieces: list[tuple],
                           patch_out: str) -> list[str]:
    """Write an edge patch moving each written-in piece to where ramps.guess had its lanes.

    first_net is the network with ramps.guess's lanes, second_net the one converted from osm_path
    with them written in. A piece is moved by the sideways offset of its leftmost lane from
    ramps.guess's leftmost lane, when that is more than LIMIT_M. The patch's shapes are lon,lat:
    netconvert reads shapes given beside an OSM file as geo coordinates and projects them like the
    OSM nodes.

    The patch names the edges netconvert's OSM import makes of a piece (osm_import.py).
    """
    import numpy as np
    import pyproj
    import shapely

    def load(path):
        r = ET.parse(path).getroot()
        return r, {e.get("id"): e for e in r.findall("edge") if e.get("function") != "internal"}

    rf, ef = load(first_net)
    _, es = load(second_net)
    loc = rf.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    osm = ET.parse(osm_path).getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways = {w.get("id"): w for w in osm.findall("way")}
    usage = node_usage(osm)

    def leftmost(edge):
        lane = max(edge.findall("lane"), key=lambda l: int(l.get("index")))
        return shapely.linestrings([tuple(map(float, p.split(",")[:2])) for p in lane.get("shape").split()])

    def signed_offset(line, ref):
        """How far line's middle lies to the right (+) of ref."""
        m = shapely.line_interpolate_point(line, 0.5, normalized=True)
        s = shapely.line_locate_point(ref, m)
        a = np.array(shapely.line_interpolate_point(ref, max(s - 1, 0)).coords[0])
        b = np.array(shapely.line_interpolate_point(ref, min(s + 1, ref.length)).coords[0])
        d = (b - a) / np.linalg.norm(b - a)
        v = np.array(m.coords[0]) - a
        return -float(d[0] * v[1] - d[1] * v[0])

    def node_xyz(nid):
        n = nodes[nid]
        x, y = proj(float(n.get("lon")), float(n.get("lat")))
        z = next((float(t.get("v")) for t in n.findall("tag") if t.get("k") == "ele"), 0.0)
        return np.array([x + off[0], y + off[1]]), z

    def moved_right(points, dist):
        pts = np.array(points)
        out = []
        for i in range(len(pts)):
            segs = []
            if i > 0:
                segs.append(pts[i] - pts[i - 1])
            if i < len(pts) - 1:
                segs.append(pts[i + 1] - pts[i])
            d = sum(s / np.linalg.norm(s) for s in segs)
            d = d / np.linalg.norm(d)
            out.append(pts[i] + dist * np.array([d[1], -d[0]]))
        return out

    patches, lines = [], []
    for acc_id, added, q_id, piece_ways in pieces:
        ref = leftmost(ef[acc_id])
        cands = [e for e in es.values() if len(e.findall("lane")) == len(ef[acc_id].findall("lane"))]
        new = min(cands, key=lambda e: float(shapely.distance(leftmost(e),
                                                              shapely.line_interpolate_point(ref, 0.5, normalized=True))))
        shift = signed_offset(leftmost(new), ref)
        if abs(shift) <= LIMIT_M:
            continue
        for wid in piece_ways:
            r = [nd.get("ref") for nd in ways[wid].findall("nd")]
            xyz = [node_xyz(n) for n in r]
            pts = moved_right([p for p, _ in xyz], -shift)
            geo = [proj(p[0] - off[0], p[1] - off[1], inverse=True) for p in pts]
            text = [f"{lon:.8f},{lat:.8f},{z:.2f}" for (lon, lat), (_, z) in zip(geo, xyz)]
            for eid, a, b in import_edges(wid, r, usage):
                patches.append(f'    <edge id="{eid}" shape="{" ".join(text[a: b + 1])}"/>')
        lines.append(f"  {acc_id}: written-in lanes {shift:+.2f} m off ramps.guess's place; moved back by an edge patch")
    with open(patch_out, "w", encoding="utf-8") as f:
        f.write("<edges>\n" + "\n".join(patches) + "\n</edges>\n")
    return lines
