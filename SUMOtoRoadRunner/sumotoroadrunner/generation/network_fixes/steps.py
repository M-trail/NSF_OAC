"""
File: generation/network_fixes/steps.py

Purpose:
- Step 9 of the network fixes (fix_for_3d): abrupt half-lane steps at road
  joints removed, by an edge patch.

Why:
- ramps.guess draws a stretch where it adds a lane half a lane to the right of
  its OSM line, so the old lanes stay in place. When that stretch runs into a
  road that already has the extra lane in the OSM, that road is drawn on its
  own line, and where the two meet - a joint with no room for a curve - every
  lane jumps sideways. On College Park: 7 such steps, road 21236 among them.

What:
- A step is a plain joint (one road on to one road, the same lane count, no
  other road entering) where a straight connection's lanes jump more than
  STEP_M sideways within AHEAD_M.
- Of the two roads, the one lying more than SHIFTED_M off its OSM line is the
  shifted stretch; the other, on its line, follows it: its line is moved
  sideways by the same amount, and so is the next road through each further
  plain joint, until a junction with room to curve the shift (a change in lane
  count, a merge, a split or a crossing). ramps.guess does not move these
  roads, so the patch stays as written.
- A road made of several OSM ways is patched way by way, each by the names of
  the edges netconvert's OSM import made of it (osm_import.py). The patch's shapes
  are lon,lat: netconvert reads shapes given beside an OSM file as geo
  coordinates and projects them like the OSM nodes.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .osm_import import import_edges, node_usage

STEP_M, AHEAD_M, SHIFTED_M = 0.5, 1.0, 1.0


def patch_steps(net_path: str, joins_path: str, osm_path: str, patch_in: str | None, patch_out: str) -> list[str]:
    """Write patch_out: patch_in's edges plus the patches removing net_path's half-lane steps
    (a road patched here replaces its line in patch_in). Return the report lines."""
    import numpy as np
    import pyproj
    import shapely

    net = ET.parse(net_path).getroot()
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    shape = {l.get("id"): np.array([tuple(map(float, q.split(",")[:2])) for q in l.get("shape").split()])
             for e in edges.values() for l in e.findall("lane")}
    osm = ET.parse(osm_path).getroot()
    nodes = {n.get("id"): n for n in osm.findall("node")}
    ways = {w.get("id"): [nd.get("ref") for nd in w.findall("nd")] for w in osm.findall("way")}
    usage = node_usage(osm)
    targets, sources = {}, {}
    for c in net.findall("connection"):
        if not c.get("from").startswith(":"):
            targets.setdefault(c.get("from"), set()).add(c.get("to"))
            sources.setdefault(c.get("to"), set()).add(c.get("from"))
    members = {}
    for j in ET.parse(joins_path).getroot().findall("join"):
        members["cluster_" + "_".join(j.get("nodes").split())] = j.get("nodes").split()

    def rev(e):
        return e[1:] if e.startswith("-") else "-" + e

    def n_lanes(e):
        return len(edges[e].findall("lane"))

    def node_xy(n):
        x, y = proj(float(nodes[n].get("lon")), float(nodes[n].get("lat")))
        return np.array([x + off[0], y + off[1]])

    def node_z(n):
        return next((float(t.get("v")) for t in nodes[n].findall("tag") if t.get("k") == "ele"), 0.0)

    def osm_node_on(way_nodes, junction):
        """The OSM node of a junction that lies on the way: itself, or a member of a joined cluster."""
        if junction in way_nodes:
            return junction
        if junction.startswith("cluster_"):
            cands = members.get(junction) or junction[len("cluster_"):].split("_")
            hits = [n for n in cands if n in way_nodes]
            return hits[0] if hits else None
        return None

    def end_junction(e):
        """The junction the edge ends at when the OSM file is read: past any cut ramps.guess made."""
        to = e.get("to")
        if to.endswith("-AddedOffRampNode") or to.endswith("-AddedOnRampNode"):
            nxt = targets.get(e.get("id"), set())
            if len(nxt) == 1:
                return edges[next(iter(nxt))].get("to")
        return to

    def way_parts(e):
        """[(way id, nodes)] covering the edge from its start to its end, way by way, or None."""
        ids = [p.get("value") for p in e.iter("param") if p.get("key") == "origId"]
        ids = ids[0].split() if ids else []
        if not ids or e.get("id").startswith("-"):
            return None
        parts = []
        at = None
        for k, w in enumerate(ids):
            r = ways.get(w)
            if r is None:
                return None
            start = osm_node_on(r, e.get("from")) if k == 0 else at
            end = osm_node_on(r, end_junction(e)) if k == len(ids) - 1 else r[-1]
            if start is None or end is None or start not in r or r.index(end) <= r.index(start):
                return None
            parts.append((w, r[r.index(start): r.index(end) + 1]))
            at = end
        return parts

    def offset_from_osm(e):
        """Sideways offset (+ left) of the middle of the edge's lanes from its OSM line."""
        parts = way_parts(e)
        if parts is None:
            return None
        lanes = sorted(e.findall("lane"), key=lambda l: int(l.get("index")))
        la, lb = shapely.linestrings(shape[lanes[0].get("id")]), shapely.linestrings(shape[lanes[-1].get("id")])
        mid = (np.array(shapely.line_interpolate_point(la, 0.5, normalized=True).coords[0]) +
               np.array(shapely.line_interpolate_point(lb, 0.5, normalized=True).coords[0])) / 2
        pts = [node_xy(n) for _, nds in parts for n in nds]
        wl = shapely.linestrings(pts)
        s = shapely.line_locate_point(wl, shapely.points(*mid))
        p0 = np.array(shapely.line_interpolate_point(wl, max(s - 1, 0)).coords[0])
        p1 = np.array(shapely.line_interpolate_point(wl, min(s + 1, wl.length)).coords[0])
        d = (p1 - p0) / np.linalg.norm(p1 - p0)
        v = mid - np.array(shapely.line_interpolate_point(wl, s).coords[0])
        return float(d[0] * v[1] - d[1] * v[0])

    def plain_joint(j, f, t):
        """A junction only joining f to t (and the opposite direction), with the same lane count."""
        entering = {e for e, el in edges.items() if el.get("to") == j} - {f, rev(t)}
        return targets.get(f) == {t} and not entering and n_lanes(f) == n_lanes(t)

    steps = {}
    for c in net.findall("connection"):
        f, t = c.get("from"), c.get("to")
        if f.startswith(":") or c.get("dir") != "s":
            continue
        j = edges[f].get("to")
        if j in steps or not plain_joint(j, f, t):
            continue
        a, b = shape[f"{f}_{c.get('fromLane')}"], shape[f"{t}_{c.get('toLane')}"]
        u = (a[-1] - a[-2]) / np.linalg.norm(a[-1] - a[-2])
        v = b[0] - a[-1]
        side, ahead = float(u[0] * v[1] - u[1] * v[0]), float(u @ v)
        if abs(side) > STEP_M and ahead < AHEAD_M:
            steps[j] = (f, t)

    patched, lines = {}, []
    for j, (f, t) in steps.items():
        of, ot = offset_from_osm(edges[f]), offset_from_osm(edges[t])
        if of is not None and abs(of) > SHIFTED_M and ot is not None and abs(ot) < SHIFTED_M:
            follower, downstream, shift = t, True, of          # the road after the step follows
        elif ot is not None and abs(ot) > SHIFTED_M and of is not None and abs(of) < SHIFTED_M:
            follower, downstream, shift = f, False, ot         # the road before the step follows
        else:
            lines.append(f"  Step at {j}: no clear shifted stretch beside a road on its line; left as it is")
            continue
        chain, e = [follower], follower
        while True:                      # on through plain joints to a junction with room to curve
            nxt = targets.get(e, set()) if downstream else sources.get(e, set())
            if len(nxt) != 1:
                break
            n = next(iter(nxt))
            j2 = edges[e].get("to") if downstream else edges[e].get("from")
            pair = (e, n) if downstream else (n, e)
            o = offset_from_osm(edges[n])
            if not plain_joint(j2, *pair) or o is None or abs(o) > 0.3 or n in chain:
                break
            chain.append(n)
            e = n
        for eid in chain:
            for wid, nds in way_parts(edges[eid]):
                pts = np.array([node_xy(n) for n in nds])
                moved = []
                for i in range(len(pts)):
                    segs = ([pts[i] - pts[i - 1]] if i > 0 else []) + ([pts[i + 1] - pts[i]] if i < len(pts) - 1 else [])
                    d = sum(s_ / np.linalg.norm(s_) for s_ in segs)
                    d = d / np.linalg.norm(d)
                    moved.append(pts[i] + shift * np.array([-d[1], d[0]]))
                geo = [proj(p[0] - off[0], p[1] - off[1], inverse=True) for p in moved]
                text = [f"{lon:.8f},{lat:.8f},{node_z(n):.2f}" for (lon, lat), n in zip(geo, nds)]
                # the edges the OSM import made of this stretch of the way, by the names it gave them
                first = ways[wid].index(nds[0])
                for key, a, b in import_edges(wid, ways[wid], usage):
                    if first <= a and b <= first + len(nds) - 1:
                        patched[key] = " ".join(text[a - first: b - first + 1])
        lines.append(f"  Step at {j}: {' '.join(chain)} moved {shift:+.2f} m to follow the shifted stretch "
                     f"{'before' if downstream else 'after'} it")

    old = ET.parse(patch_in).getroot() if patch_in else ET.Element("edges")
    out = [f'    <edge id="{e.get("id")}" shape="{e.get("shape")}"/>' for e in old.findall("edge") if e.get("id") not in patched]
    out += [f'    <edge id="{k}" shape="{s}"/>' for k, s in patched.items()]
    with open(patch_out, "w", encoding="utf-8") as fh:
        fh.write("<edges>\n" + "\n".join(out) + "\n</edges>\n")
    return [f"  Half-lane steps at road joints: {len(steps)}; roads moved to remove them: {len(patched)}"] + lines
