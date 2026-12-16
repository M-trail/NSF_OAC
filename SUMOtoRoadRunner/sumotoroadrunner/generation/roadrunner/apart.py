"""
File: generation/roadrunner/apart.py

Purpose:
- Lanes of two roads kept off each other in RoadRunner's .xodr, by two rules that hold for any area. The OSM
  is not changed and RoadRunner builds once.

Why they lie on each other at all: RoadRunner's OpenStreetMap import draws a road's lanes (3.5 m each) on its OSM
line and ends every road about 7 m from the OSM node where it meets others, whatever the angle (College Park:
median 7.0 m in every angle range). So where two lines meet at a shallow angle (a ramp leaving or joining, a
divided road splitting) or run closer than their lanes are wide (the two directions of a divided road), the
lanes of the two roads lie on each other outside the junction. RoadRunner's own scene hides this with an overlap
group; its .xodr, and the SUMO network made from it, keep it.

The rules, in the order a build runs them; the second works only where the first could not clear the lanes:
1. shift_lanes(): the lanes of the road that gives way move sideways in the .xodr (its laneOffset) by how far
   they lie on the other road's plus SHIFT_MARGIN, growing and fading by SHIFT_TAPER; the junction paths at an
   end that moves go with it (each path the move of the road end it names), and a road joined straight on
   there fades the move out along it and passes on what reaches its far end (since 2026-11-04). Repeated
   until no lanes lie on each other; a pair still on each other after
   SHIFT_ESCALATE rounds moves half each (the road giving way is squeezed). A road that would have to move more
   than SHIFT_MAX, or is still on another after SHIFT_ROUNDS, goes back as RoadRunner built it, with everything
   its moves were carried into: such a place is left, not made worse.
2. fold_squeezed(), for what is still left: a road whose lanes lie on another road's, with both ends on
   junctions and no longer than SHORT_M (two junction reaches), lies inside the junctions: it is folded into
   them (fold.py).
A roundabout's or traffic circle's ring (junction=roundabout/circular) is never moved or folded: the other road
gives way. Lanes more than CLEAR_M apart in height pass over each other. Roads crossing at more than MEET_DEG want
to pass over one another, not to move aside: they are left alone and counted (a height matter, not this one).

Until 2026-11-04 a rule between these two moved the OSM lines of the pairs rule 1 left and had RoadRunner build
again; the OSM is now kept as it is tagged. Without it, on RoadRunner's first builds
of 2026-11-02 (development checks rr_no_osm_moves_2611041):
- College Park: 166 road pairs, 11,292 m2 -> 23 after rule 1 -> 21 after rule 2 (4,427 m2);
- Arlington: 542 road pairs, 28,639 m2 -> 29 after rule 1 -> 25 after rule 2 (2,564 m2).
What is left is mostly a motorway and its ramp side by side at 2-6 degrees for 80-166 m: the ramp's lanes would
have to move more than SHIFT_MAX. Allowed 14 m, rule 1 cleared them all, but the junction paths at those ramps
then jogged sideways (11.5 m within 14 m at the worst); not adopted.
"""

from __future__ import annotations

import collections
import copy
import math
import os
import tempfile
import xml.etree.ElementTree as ET

import numpy as np
import pyproj
import shapely
from shapely.geometry import LineString, Polygon

from . import fold as fold_module
from .xodr_lanes import cubic, reference, road_lanes

LANE_TYPES = ("driving", "restricted", "bidirectional")
CLEAR_M = 4.0          # lanes this far apart in height pass over each other
MEET_DEG = 75.0        # roads meeting at more than this cross: a height matter, left alone
SHORT_M = 14.0         # rule 3: two junction reaches (folding up to 30 m joined Arlington's junctions into
                       # knots where SUMO's cars jammed)
SHIFT_MARGIN = 0.2     # rule 1: the .xodr is exact, so a small margin is enough
SHIFT_TAPER = 0.15     # rule 1: 1 m sideways in 1 / 0.15 = 6.7 m along
SHIFT_MAX = 7.0        # rule 1 moves a road's lanes at most two of RoadRunner's lanes aside; one needing more is left
SHIFT_ROUNDS = 15
SHIFT_ESCALATE = 5     # after this many rounds a pair still on each other moves half each, whatever the class
RING = ("roundabout", "circular")
RANK = {"motorway": 10, "trunk": 9, "primary": 8, "secondary": 7, "tertiary": 6, "unclassified": 5,
        "residential": 4, "living_street": 3, "service": 2}


def rank(highway: str) -> float:
    """Which of two roads gives way: the lower number. A ramp (_link) gives way to every road that is not one;
    among ramps, and among the rest, the lower class does."""
    base = highway[:-5] if highway.endswith("_link") else highway
    return RANK.get(base, 1) - (10.0 if highway.endswith("_link") else 0.0)


def spread(s, v, slope):
    """The smallest profile at least v everywhere that rises and falls by at most slope per metre of s."""
    out = np.array(v, dtype=float)
    for k in range(1, len(out)):
        out[k] = max(out[k], out[k - 1] - (s[k] - s[k - 1]) * slope)
    for k in range(len(out) - 2, -1, -1):
        out[k] = max(out[k], out[k + 1] - (s[k + 1] - s[k]) * slope)
    return out


def lane_polygon(xy, heading, width):
    d = np.column_stack([np.cos(heading), np.sin(heading)])
    n = np.column_stack([-d[:, 1], d[:, 0]]) * (np.asarray(width) / 2)[:, None]
    p = Polygon(np.vstack([xy + n, (xy - n)[::-1]]))
    return p if p.is_valid else p.buffer(0)


def road_lane_samples(xodr, step=0.5):
    """Lanes of roads outside junctions: [(road, lane id, s, xy, z, heading, width)], s for every point."""
    out = []
    for r in ET.parse(xodr).getroot().findall("road"):
        if r.get("junction", "-1") != "-1":
            continue
        length = float(r.get("length"))
        s = np.append(np.arange(0.0, length, step), length)
        starts = [float(sec.get("s")) for sec in r.findall("lanes/laneSection")]
        which = np.clip(np.searchsorted(starts, s, side="right") - 1, 0, len(starts) - 1)
        index = {}
        for k in range(len(starts)):        # the points road_lanes gives each section, its shared end included
            m = np.flatnonzero(which == k)
            if k + 1 < len(starts) and len(m):
                m = np.union1d(m, np.flatnonzero(np.isclose(s, starts[k + 1])))
            index[k] = m
        for ln in road_lanes(r, step, set(LANE_TYPES)):
            ss = s[index[ln.section]]
            if len(ss) != len(ln.xy):
                ss = np.linspace(ss[0], ss[-1], len(ln.xy))
            out.append((r.get("id"), ln.lane_id, ss, ln.xy, ln.z, ln.heading, ln.width))
    return out


def overlaps(samples):
    """Lanes of two roads lying on each other: ({(road a, road b): [overlap polygons]}, lane polygons,
    {(road a, road b): m2 of roads crossing at more than MEET_DEG})."""
    polys = [lane_polygon(xy, h, w) for (_, _, _, xy, _, h, w) in samples]
    tree = shapely.STRtree(polys)
    found, crossing = collections.defaultdict(list), collections.Counter()
    for i, j in zip(*tree.query(polys, predicate="intersects")):
        if i >= j or samples[i][0] == samples[j][0]:
            continue
        inter = polys[i].intersection(polys[j])
        if inter.area < 0.05:
            continue
        c = np.array(inter.centroid.coords[0])
        ki = int(np.argmin(np.hypot(*(samples[i][3] - c).T)))
        kj = int(np.argmin(np.hypot(*(samples[j][3] - c).T)))
        if abs(samples[i][4][ki] - samples[j][4][kj]) > CLEAR_M:
            continue
        pair = tuple(sorted((samples[i][0], samples[j][0])))
        if abs(math.cos(samples[i][5][ki] - samples[j][5][kj])) < math.cos(math.radians(MEET_DEG)):
            crossing[pair] += inter.area
        else:
            found[pair].append(inter)
    return found, polys, crossing


def overlap_count(xodr) -> dict:
    """How much lane surface of two roads lies on each other (not passing over, not crossing)."""
    found, _, crossing = overlaps(road_lane_samples(xodr))
    return {"road pairs": len(found), "m2": round(sum(p.area for ps in found.values() for p in ps), 1),
            "crossing pairs left (height)": len(crossing), "crossing m2": round(sum(crossing.values()), 1)}


def overlap_pairs(xodr) -> set:
    """The road pairs (each sorted) whose lanes lie on each other: what is left for the next rule."""
    return set(overlaps(road_lane_samples(xodr))[0])


def is_ring(tags) -> bool:
    """A way of a roundabout or a traffic circle: its ring is a junction of its own and is never moved or folded
    (moved, RoadRunner rebuilt Washington Circle's lane connections and SUMO's cars took wrong lanes)."""
    return tags.get("junction") in RING


def match_roads(root, osm_path):
    """{.xodr road outside junctions: (OSM way id, its highway tag, on a ring)}: the way nearest to most of the
    points of its reference line (every 1 m, within 5 m), as osm_info matches them."""
    to_xy = pyproj.Transformer.from_crs("EPSG:4326", root.find("header/geoReference").text.strip(), always_xy=True)
    osm = ET.parse(osm_path).getroot()
    pos = {n.get("id"): to_xy.transform(float(n.get("lon")), float(n.get("lat"))) for n in osm.findall("node")}
    ids, lines, kinds = [], [], []
    for w in osm.findall("way"):
        tags = {t.get("k"): t.get("v") for t in w.findall("tag")}
        pts = [pos[nd.get("ref")] for nd in w.findall("nd") if nd.get("ref") in pos]
        if "highway" in tags and len(pts) >= 2:
            ids.append(w.get("id"))
            lines.append(LineString(pts))
            kinds.append((tags["highway"], is_ring(tags)))
    tree = shapely.STRtree(lines)
    out = {}
    for r in root.findall("road"):
        if r.get("junction", "-1") != "-1":
            continue
        length = float(r.get("length"))
        s = np.append(np.arange(0.0, length, 1.0), length)
        x, y, _ = reference(r, s)
        _, hit = tree.query_nearest(shapely.points(np.column_stack([x, y])), max_distance=5.0)
        if len(hit):
            k = collections.Counter(hit.tolist()).most_common(1)[0][0]
            out[r.get("id")] = (ids[k], kinds[k][0], kinds[k][1])
    return out


# ---- rule 3: short roads squeezed between junctions folded into them -----------------------------------------

def fold_squeezed(src, dst, osm_path) -> dict:
    """Write src with its short roads (at most SHORT_M, both ends on junctions, not on a ring) whose lanes lie
    on another road's folded into their junctions, as dst (rule 3). osm_path: the OSM the roads were drawn from.
    Returns counts."""
    samples = road_lane_samples(src)
    found, _, _ = overlaps(samples)
    root = ET.parse(src).getroot()
    roads = {r.get("id"): r for r in root.findall("road")}
    ring = {rid for rid, (_, _, on_ring) in match_roads(root, osm_path).items() if on_ring}

    def between_junctions(r):
        ends = [r.find(f"link/{t}") for t in ("predecessor", "successor")]
        return all(e is not None and e.get("elementType") == "junction" for e in ends)

    squeezed = sorted({rid for pair in found for rid in pair
                       if float(roads[rid].get("length")) <= SHORT_M and between_junctions(roads[rid])
                       and rid not in ring})
    if not squeezed:
        if os.path.abspath(src) != os.path.abspath(dst):
            ET.ElementTree(root).write(dst, encoding="UTF-8", xml_declaration=True)
        return {"short roads folded": 0}
    counts = fold_module.fold(src, dst, only=squeezed)
    return {"short roads folded": counts["tiny roads folded"], "junctions joined": counts["junctions merged away"]}


# ---- rule 1: lanes moved sideways in the .xodr ---------------------------------------------------------------

def _offset_plus(road_el, s_knots, delta):
    """The road's laneOffset plus the piecewise linear delta through (s_knots, delta). One record per s (to the
    1e-6 m the file keeps) and none at the road's end: until 2026-11-04 a record started at the end (the last
    knot) and, where the file's rounded s met the knot's own, two at one s; RoadRunner drops such entries on
    import with a warning (College Park build 2611041359: 549 and 100 roads)."""
    lanes = road_el.find("lanes")
    length = float(road_el.get("length"))
    old = sorted(tuple(float(e.get(k)) for k in ("s", "a", "b", "c", "d")) for e in lanes.findall("laneOffset"))
    old = old or [(0.0, 0.0, 0.0, 0.0, 0.0)]
    starts = sorted({round(float(s), 6) for s in [o[0] for o in old] + list(s_knots) if float(s) < length - 1e-6}
                    | {round(old[0][0], 6)})
    new = []
    for k, s0 in enumerate(starts):
        o = max((r for r in old if r[0] <= s0 + 1e-6), key=lambda r: r[0], default=old[0])
        u = s0 - o[0]
        a = o[1] + o[2] * u + o[3] * u * u + o[4] * u ** 3
        b = o[2] + 2 * o[3] * u + 3 * o[4] * u * u
        c, d = o[3] + 3 * o[4] * u, o[4]
        s1 = starts[k + 1] if k + 1 < len(starts) else (length if length > s0 + 1e-6 else s0 + 1.0)
        d0, d1 = np.interp(s0, s_knots, delta), np.interp(s1, s_knots, delta)
        new.append((s0, a + d0, b + (d1 - d0) / max(s1 - s0, 1e-9), c, d))
    for e in lanes.findall("laneOffset"):
        lanes.remove(e)
    for k, (s0, a, b, c, d) in enumerate(new):
        lanes.insert(k, ET.Element("laneOffset", {"s": f"{s0:.6f}", "a": f"{a:.9e}", "b": f"{b:.9e}",
                                                  "c": f"{c:.9e}", "d": f"{d:.9e}"}))


def shift_lanes(src, osm_path, dst, step=0.5) -> dict:
    """Write src with the lanes of the road that gives way moved sideways off the other road wherever lanes of two
    roads lie on each other, as dst (rule 1). Returns counts."""
    tree = ET.parse(src)
    root = tree.getroot()
    roads = {r.get("id"): r for r in root.findall("road")}
    matched = match_roads(root, osm_path)
    road_rank = {rid: rank(kind) for rid, (_, kind, _) in matched.items()}
    ring = {rid for rid, (_, _, on_ring) in matched.items() if on_ring}      # never moves

    def joined(road_id, at_start):
        """(road, at its start?) joined to this road's start or end: junction paths, a road linked directly."""
        link = roads[road_id].find("link/predecessor" if at_start else "link/successor")
        if link is None:
            return []
        if link.get("elementType") == "road":
            other = link.get("elementId")
            return [(other, link.get("contactPoint", "start") == "start")] if other in roads else []
        out = []
        for cid, c in roads.items():
            if c.get("junction") != link.get("elementId"):
                continue
            for tag, start in (("predecessor", True), ("successor", False)):
                e = c.find(f"link/{tag}")
                if e is not None and e.get("elementType") == "road" and e.get("elementId") == road_id:
                    # a path names the end of the road it joins; a road with both ends on one junction has paths
                    # at either end (Arlington road 1095, 12 m: both ends' moves went into every path of it)
                    if e.get("contactPoint") in ("start", "end") and (e.get("contactPoint") == "start") != at_start:
                        continue
                    out.append((cid, start))
        return out

    report = collections.Counter()
    side_of, pair_rounds = {}, collections.Counter()
    saved = {}                                     # road -> its laneOffset records before this rule
    applied = collections.Counter()                # road -> how far its lanes have been moved, at most
    kids, parents = collections.defaultdict(set), collections.defaultdict(set)    # moves carried over a joint
    work = tempfile.mkdtemp(prefix="apart_")
    tmp = os.path.join(work, "x.xodr")
    for rnd in range(SHIFT_ROUNDS + 1):
        tree.write(tmp, encoding="UTF-8", xml_declaration=True)
        samples = road_lane_samples(tmp, step)
        found, polys, crossing = overlaps(samples)
        report["rounds"] = rnd
        if not found or rnd == SHIFT_ROUNDS:
            break
        by_road = collections.defaultdict(list)
        for smp in samples:
            by_road[smp[0]].append(smp)
        area_of = {rid: shapely.union_all([polys[k] for k, smp in enumerate(samples) if smp[0] == rid])
                   for rid in {r for pair in found for r in pair}}
        asks = collections.defaultdict(list)      # road -> [(s, signed move along its left normal)]
        for (a, b), parts in found.items():
            place = shapely.union_all(parts)
            ra, rb = road_rank.get(a, 1.0), road_rank.get(b, 1.0)
            pair_rounds[(a, b)] += 1
            if a in ring and b in ring:
                continue
            if a in ring or b in ring:            # a ring stays; the other road gives way
                ra, rb = (np.inf if a in ring else 0.0), (np.inf if b in ring else 0.0)
            elif pair_rounds[(a, b)] > SHIFT_ESCALATE:
                ra = rb = 0.0                     # still on each other: the one giving way has no room; both move
            for mover, other, frac in ((a, b, 1.0 if ra < rb else 0.0 if ra > rb else 0.5),
                                       (b, a, 1.0 if rb < ra else 0.0 if rb > ra else 0.5)):
                if frac == 0.0:
                    continue
                length = float(roads[mover].get("length"))
                s_arr = np.append(np.arange(0.0, length, step), length)
                x, y, h = reference(roads[mover], s_arr)
                p = np.column_stack([x, y])
                n = np.column_stack([-np.sin(h), np.cos(h)])
                lo, hi = np.full(len(s_arr), np.inf), np.full(len(s_arr), -np.inf)
                for (_, _, ss, lxy, _, _, w) in by_road[mover]:     # the road's lanes across each s
                    idx = np.searchsorted(s_arr, ss)
                    ok = (idx < len(s_arr)) & np.isclose(s_arr[np.minimum(idx, len(s_arr) - 1)], ss)
                    for k, j in zip(np.flatnonzero(ok), idx[ok]):
                        t = float(np.dot(lxy[k] - p[j], n[j]))
                        lo[j], hi[j] = min(lo[j], t - w[k] / 2), max(hi[j], t + w[k] / 2)
                ok = np.isfinite(lo) & (shapely.distance(shapely.points(p), place) < 30.0)
                across = []
                for j in np.flatnonzero(ok):
                    seg = LineString([p[j] + n[j] * (lo[j] - SHIFT_MARGIN - 3), p[j] + n[j] * (hi[j] + SHIFT_MARGIN + 3)])
                    cut = seg.intersection(area_of[other])
                    ts = [float(np.dot(np.array(q) - p[j], n[j])) for g in getattr(cut, "geoms", [cut])
                          if not g.is_empty and hasattr(g, "coords") for q in g.coords]
                    if ts:
                        across.append((j, min(ts), max(ts)))
                if not across:
                    continue
                if (mover, other) not in side_of:     # where most of the other road lies, kept from round to round
                    side_of[(mover, other)] = 1 if sum((t0 + t1) / 2 - (lo[j] + hi[j]) / 2 for j, t0, t1 in across) > 0 else -1
                side = side_of[(mover, other)]
                for j, t0, t1 in across:
                    depth = (hi[j] + SHIFT_MARGIN - t0) if side > 0 else (t1 - (lo[j] - SHIFT_MARGIN))
                    if depth > 0.01:
                        asks[mover].append((s_arr[j], -side * frac * depth))
        shifts = {}
        for rid, items in asks.items():
            length = float(roads[rid].get("length"))
            s_arr = np.append(np.arange(0.0, length, step), length)
            pos, neg = np.zeros(len(s_arr)), np.zeros(len(s_arr))
            for s0, v in items:
                j = int(np.argmin(np.abs(s_arr - s0)))
                if v > 0:
                    pos[j] = max(pos[j], v)
                else:
                    neg[j] = max(neg[j], -v)
            shifts[rid] = (s_arr, spread(s_arr, pos, SHIFT_TAPER) - spread(s_arr, neg, SHIFT_TAPER))
        # A move that reaches a road's end goes on into what is joined there: a junction path takes it at that end
        # (it blends between its two ends' moves), a road joined directly takes it at its end and fades it out.
        # What a road's whole move (its own and what it took) leaves at its other end goes on from there too, so
        # a short road between a moved road and a junction takes its junction paths with it (since 2026-11-04;
        # before, only a road's own move went on, one joint deep: College Park road 573, 2.4 m, took 1187's move,
        # but the paths at its other end stayed 2.5 m off its lanes).
        end_move = {}                                # (junction path, at its start?) -> its move there
        sent = collections.Counter()                 # (road, at its start?) -> the move already passed on there
        todo = [(rid, at) for rid in list(shifts) for at in (True, False)]
        while todo:
            rid, at_start = todo.pop()
            s_arr, shift = shifts[rid]
            val = float(shift[0] if at_start else shift[-1])
            new = val - sent[(rid, at_start)]
            if abs(new) < 0.01:
                continue
            sent[(rid, at_start)] = val
            _, _, h = reference(roads[rid], np.array([0.0 if at_start else float(s_arr[-1])]))
            v = new * np.array([-math.sin(h[0]), math.cos(h[0])])
            for oid, o_start in joined(rid, at_start):
                if oid == rid:
                    continue
                lo_ = float(roads[oid].get("length"))
                _, _, ho = reference(roads[oid], np.array([0.0 if o_start else lo_]))
                add = float(np.dot(v, [-math.sin(ho[0]), math.cos(ho[0])]))
                kids[rid].add(oid)
                parents[oid].add(rid)
                if roads[oid].get("junction", "-1") != "-1":
                    end_move[(oid, o_start)] = end_move.get((oid, o_start), 0.0) + add
                    continue
                s_o = np.append(np.arange(0.0, lo_, step), lo_)
                fade = np.clip(abs(add) - (s_o if o_start else lo_ - s_o) * SHIFT_TAPER, 0, None) * np.sign(add)
                shifts[oid] = (s_o, (np.interp(s_o, *shifts[oid]) if oid in shifts else 0.0) + fade)
                sent[(oid, o_start)] += add          # taken from rid: not passed back to it
                todo += [(oid, True), (oid, False)]
        for (oid, _), _ in list(end_move.items()):
            lo_ = float(roads[oid].get("length"))
            shifts[oid] = (np.array([0.0, lo_]),
                           np.array([end_move.get((oid, True), 0.0), end_move.get((oid, False), 0.0)]))
        for rid, (s_arr, shift) in shifts.items():
            if np.abs(shift).max() < 0.01:
                continue
            if rid not in saved:
                saved[rid] = [copy.deepcopy(e) for e in roads[rid].find("lanes").findall("laneOffset")]
            keep = np.r_[True, np.abs(np.diff(shift, 2)) > 1e-6, True] if len(shift) > 2 else np.ones(len(shift), bool)
            _offset_plus(roads[rid], s_arr[keep], shift[keep])
    # how far each road's lanes ended up from where RoadRunner put them
    for rid in saved:
        length = float(roads[rid].get("length"))
        s_arr = np.append(np.arange(0.0, length, step), length)
        before = cubic(sorted(tuple(float(e.get(k)) for k in "sabcd") for e in saved[rid]), s_arr)
        after = cubic(sorted(tuple(float(e.get(k)) for k in "sabcd")
                             for e in roads[rid].find("lanes").findall("laneOffset")), s_arr)
        applied[rid] = float(np.abs(after - before).max())
    # a road still on another, or moved further than SHIFT_MAX, goes back to how RoadRunner built it, and so does
    # every road a move of it was carried into (and theirs): a place that cannot be cleared is left, not worsened
    back = {r for pair in found for r in pair} | {r for r, v in applied.items()
                                                 if v > SHIFT_MAX and roads[r].get("junction", "-1") == "-1"}
    todo = list(back)
    while todo:
        r = todo.pop()
        for k in kids[r] | parents[r]:
            if k not in back:
                back.add(k)
                todo.append(k)
    for rid in back & set(saved):
        lanes = roads[rid].find("lanes")
        for e in lanes.findall("laneOffset"):
            lanes.remove(e)
        for k, e in enumerate(saved[rid]):
            lanes.insert(k, e)
    moved = {r for r in applied if r not in back and roads[r].get("junction", "-1") == "-1"}
    report["roads moved"] = len(moved)
    report["largest move m"] = round(max((applied[r] for r in moved), default=0.0), 2)
    report["roads left as built (not cleared)"] = sum(1 for r in back if roads[r].get("junction", "-1") == "-1")
    tree.write(dst, encoding="UTF-8", xml_declaration=True)
    os.remove(tmp)
    os.rmdir(work)
    return dict(report)
