"""
File: generation/roadrunner/fold.py

Purpose:
- Roads shorter than TINY m whose both ends are junctions, folded into the
  junction, in a copy of RoadRunner's .xodr that only netconvert reads.
- Given a list (fold(..., only=...)), those roads folded and nothing else: apart.py's short roads squeezed
  between junctions, in the .xodr a build keeps.

RoadRunner's OpenStreetMap import leaves a few roads of 1 cm to 1 m between two junctions, two of them with
both ends on one junction (College Park: 31). netconvert stretches the lanes of such a road to the junction
outlines, across the junction, up to 12.7 m away from the .xodr (roads 1182, 1259 and 1854 there). Here such a
road becomes part of the junction:
- its two junctions become one (the lower id is kept);
- every path through it (a connecting road in, the road's lane, a connecting road out) becomes one connecting
  road from the road before to the road after, whose reference line is that chain's lane centre line (x, y, z)
  and whose one right lane is centred on it, so SUMO's junction path keeps the .xodr's shape;
- the road and the connecting roads into and out of it go.
Joining two junctions can leave another road between them with both ends on the one junction now (College Park:
4 roads of 1.01, 2.34, 6.4 and 30.1 m). Such a road crosses the junction, and a SUMO junction outline cannot have
a hole for it: the outline that kept it out came apart, the convex hull put back over it, and netconvert
stretched its lanes up to 15 m. So a road whose both ends are on one junction is folded the same way when it is
at most LOOP m long; a longer one is a road of its own that leaves and comes back.
Everything else in the file is unchanged. The RoadRunner scene keeps the road; only the SUMO side changes.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict

import numpy as np

from .xodr_lanes import read_lanes

TINY = 1.0
LOOP = 50.0
LANE_TYPES = ("driving", "restricted", "bidirectional")


def lane_centres(xodr) -> dict:
    """(road, lane id) -> x, y, z of the lane's centre line in the road's s order, sections joined."""
    pieces = defaultdict(list)
    for ln in read_lanes(xodr, step=0.25, types=LANE_TYPES):
        pieces[(ln.road, ln.lane_id)].append((ln.section, np.column_stack([ln.xy, ln.z])))
    return {k: np.vstack([p for _, p in sorted(v, key=lambda t: t[0])]) for k, v in pieces.items()}


def travel(pts, lane_id):
    """A lane's points in the direction it is driven (left lanes against the road's s)."""
    return pts if lane_id < 0 else pts[::-1]


def lane_link(road, lane_id, side):
    for ln in road.iter("lane"):
        if ln.get("id") == str(lane_id):
            e = ln.find(f"link/{side}")
            return int(e.get("id")) if e is not None else None
    return None


def nearest_lane(centres, road_id, contact, point):
    """The lane of a road whose end at the contact point is nearest to a point (for a missing lane link)."""
    best = None
    for (rid, lid), pts in centres.items():
        if rid != road_id:
            continue
        end = pts[0] if contact == "start" else pts[-1]
        d = math.dist(end[:2], point[:2])
        if best is None or d < best[0]:
            best = (d, lid)
    return best[1] if best else None


def connecting_road(rid, jid, a_road, a_lane, b_road, b_lane, pts, like):
    """A connecting road whose reference line runs through pts, one right lane of the template's width centred
    on it, linked from (a_road, a_lane) to (b_road, b_lane)."""
    keep = np.concatenate([[True], np.hypot(*np.diff(pts[:, :2], axis=0).T) > 1e-3])
    pts = pts[keep]
    seg = np.hypot(*np.diff(pts[:, :2], axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    width = next(float(ln.find("width").get("a")) for ln in like.iter("lane")
                 if ln.get("id") != "0" and ln.find("width") is not None)
    road = ET.Element("road", {"name": f"Fold {a_road}_{a_lane} {b_road}_{b_lane}", "length": f"{s[-1]:.16e}",
                               "id": rid, "junction": jid})
    link = ET.SubElement(road, "link")
    ET.SubElement(link, "predecessor", {"elementType": "road", "elementId": a_road,
                                        "contactPoint": "end" if a_lane < 0 else "start"})
    ET.SubElement(link, "successor", {"elementType": "road", "elementId": b_road,
                                      "contactPoint": "start" if b_lane < 0 else "end"})
    if like.find("type") is not None:
        road.append(like.find("type"))
    plan = ET.SubElement(road, "planView")
    elev = ET.SubElement(road, "elevationProfile")
    for k in range(len(seg)):
        hdg = math.atan2(pts[k + 1, 1] - pts[k, 1], pts[k + 1, 0] - pts[k, 0])
        g = ET.SubElement(plan, "geometry", {"s": f"{s[k]:.16e}", "x": f"{pts[k, 0]:.16e}", "y": f"{pts[k, 1]:.16e}",
                                             "hdg": f"{hdg:.16e}", "length": f"{seg[k]:.16e}"})
        ET.SubElement(g, "line")
        ET.SubElement(elev, "elevation", {"s": f"{s[k]:.16e}", "a": f"{pts[k, 2]:.16e}",
                                          "b": f"{(pts[k + 1, 2] - pts[k, 2]) / seg[k]:.16e}", "c": "0", "d": "0"})
    lanes = ET.SubElement(road, "lanes")
    ET.SubElement(lanes, "laneOffset", {"s": "0", "a": f"{width / 2:.16e}", "b": "0", "c": "0", "d": "0"})
    sec = ET.SubElement(lanes, "laneSection", {"s": "0", "singleSide": "false"})
    ET.SubElement(ET.SubElement(sec, "center"), "lane", {"id": "0", "type": "none", "level": "false"})
    lane = ET.SubElement(ET.SubElement(sec, "right"), "lane", {"id": "-1", "type": "driving", "level": "false"})
    ll = ET.SubElement(lane, "link")
    ET.SubElement(ll, "predecessor", {"id": str(a_lane)})
    ET.SubElement(ll, "successor", {"id": str(b_lane)})
    ET.SubElement(lane, "width", {"sOffset": "0", "a": f"{width:.16e}", "b": "0", "c": "0", "d": "0"})
    return road


def fold(src: str, dst: str, only=None) -> dict:
    """Write src with its tiny roads folded into their junctions as dst; returns counts. Given only (road ids),
    those roads are folded instead and nothing else ("tiny roads folded" then counts them)."""
    tree = ET.parse(src)
    root = tree.getroot()
    roads = {r.get("id"): r for r in root.findall("road")}
    juncs = {j.get("id"): j for j in root.findall("junction")}
    centres = lane_centres(src)
    next_id = max((int(r) for r in roads if r.isdigit()), default=0) + 1

    def ends(road):
        return {side: road.find(f"link/{side}") for side in ("predecessor", "successor")}

    if only is not None:
        tiny = sorted((rid for rid in only if rid in roads), key=lambda rid: float(roads[rid].get("length")))
    else:
        tiny = sorted((rid for rid, r in roads.items() if r.get("junction", "-1") == "-1"
                       and float(r.get("length")) < TINY
                       and all(e is not None and e.get("elementType") == "junction" for e in ends(r).values())),
                      key=lambda rid: float(roads[rid].get("length")))
    report = {"tiny roads folded": 0, "roads with both ends on one junction folded": 0, "junctions merged away": 0,
              "paths through them": 0, "connecting roads removed": 0, "dead ends dropped": 0, "lane links guessed": 0}

    def merge(keep, gone):
        """Junction gone becomes part of junction keep."""
        for c in juncs[gone].findall("connection"):
            juncs[keep].append(c)
        for r in roads.values():
            if r.get("junction") == gone:
                r.set("junction", keep)
            for e in r.findall("link/*"):
                if e.get("elementType") == "junction" and e.get("elementId") == gone:
                    e.set("elementId", keep)
        root.remove(juncs.pop(gone))
        report["junctions merged away"] += 1

    def fold_road(rid):
        """The road becomes part of its junction (its two junctions joined first); every path through it
        becomes one connecting road."""
        nonlocal next_id
        R = roads[rid]
        e = ends(R)
        j0, j1 = e["predecessor"].get("elementId"), e["successor"].get("elementId")
        if j0 != j1:
            keep, gone = sorted((j0, j1), key=lambda j: (len(j), j))
            merge(keep, gone)
        jid = R.find("link/predecessor").get("elementId")
        J = juncs[jid]
        new, gone_roads = [], set()
        for lane in R.iter("lane"):
            r = int(lane.get("id"))
            if r == 0 or lane.get("type") not in LANE_TYPES:
                continue
            entry = "start" if r < 0 else "end"     # where a car enters this lane of the tiny road
            ins, outs = [], []
            for c in J.findall("connection"):
                C = roads[c.get("connectingRoad")]
                far = "successor" if c.get("contactPoint") == "start" else "predecessor"
                to = C.find(f"link/{far}")
                if c.get("incomingRoad") == rid:     # out of the tiny road
                    for ll in c.findall("laneLink"):
                        if int(ll.get("from")) != r or (C.get("id"), int(ll.get("to"))) not in centres:
                            continue
                        d = int(ll.get("to"))
                        b = lane_link(C, d, far)
                        pts = travel(centres[(C.get("id"), d)], d)
                        if b is None:
                            b = nearest_lane(centres, to.get("elementId"), to.get("contactPoint"), pts[-1])
                            report["lane links guessed"] += 1
                        outs.append((C, d, to.get("elementId"), b, pts))
                elif to is not None and to.get("elementType") == "road" and to.get("elementId") == rid \
                        and to.get("contactPoint") == entry:     # into the tiny road
                    for ll in c.findall("laneLink"):
                        cl = int(ll.get("to"))
                        if (C.get("id"), cl) not in centres:
                            continue
                        pts = travel(centres[(C.get("id"), cl)], cl)
                        nxt = lane_link(C, cl, far)
                        if nxt is None:
                            nxt = nearest_lane(centres, rid, entry, pts[-1])
                            report["lane links guessed"] += 1
                        if nxt == r:
                            ins.append((c.get("incomingRoad"), int(ll.get("from")), C, cl, pts))
            mid = travel(centres[(rid, r)], r)
            for a_road, a_lane, C, cl, p_in in ins:
                if not outs:
                    report["dead ends dropped"] += 1
                for D, d, b_road, b_lane, p_out in outs:
                    if rid in (a_road, b_road):
                        continue
                    path = np.vstack([p_in, mid, p_out])
                    road = connecting_road(str(next_id), jid, a_road, a_lane, b_road, b_lane, path, C)
                    centres[(str(next_id), -1)] = path
                    new.append((road, a_road, a_lane))
                    next_id += 1
                    report["paths through them"] += 1
            gone_roads |= {C.get("id") for _, _, C, _, _ in ins} | {D.get("id") for D, _, _, _, _ in outs}
        for c in list(J.findall("connection")):
            if c.get("incomingRoad") == rid or c.get("connectingRoad") in gone_roads:
                J.remove(c)
        for g in gone_roads | {rid}:
            root.remove(roads.pop(g))
        report["connecting roads removed"] += len(gone_roads)
        at = list(root).index(J)
        for k, (road, a_road, a_lane) in enumerate(new):
            root.insert(at + k, road)
            roads[road.get("id")] = road
            c = ET.SubElement(J, "connection", {"incomingRoad": a_road, "connectingRoad": road.get("id"),
                                               "contactPoint": "start"})
            ET.SubElement(c, "laneLink", {"from": str(a_lane), "to": "-1"})

    for rid in tiny:
        if rid in roads:
            fold_road(rid)
            report["tiny roads folded"] += 1

    def on_one_junction(road):
        e = ends(road)
        return (road.get("junction", "-1") == "-1" and float(road.get("length")) <= LOOP
                and all(x is not None and x.get("elementType") == "junction" for x in e.values())
                and e["predecessor"].get("elementId") == e["successor"].get("elementId"))

    for rid in sorted((rid for rid, r in roads.items() if only is None and on_one_junction(r)),
                      key=lambda rid: float(roads[rid].get("length"))):
        fold_road(rid)
        report["roads with both ends on one junction folded"] += 1
    for J in juncs.values():
        for k, c in enumerate(J.findall("connection")):
            c.set("id", str(k))
    tree.write(dst, encoding="UTF-8", xml_declaration=True)
    return report
