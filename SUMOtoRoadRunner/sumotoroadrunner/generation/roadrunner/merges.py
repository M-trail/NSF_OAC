"""
File: generation/roadrunner/merges.py

Purpose:
- RoadRunner's merges joined (part of step 3 of the build, after the lanes are kept apart). RoadRunner's
  OpenDRIVE export draws a merge as a pinch: the merging road's junction path narrows from a full lane to nothing,
  with no lane after it, and ends where the road it joins starts lanes from nothing; the merging road's other
  lanes often have no path at all. Read back, RoadRunner draws the two touching at a point, as if not joined
  (College Park build 2611041359: 31 such paths, every one ending where lanes open from nothing; Terrapin Trail,
  road 1114, onto University Boulevard East, road 1548; RoadRunner's own first builds have 29 to 36).

    join_merges(xodr_in, xodr_out) -> counts

The rule, one for every area:
- a junction path whose lane narrows from at least FULL to under NARROW with no lane after it keeps its full width
  (the width it starts with) and runs on into the nearest lane of the road it leads into that is at least FULL
  wide there: its laneOffset blends, along the path, to where that lane starts, and its lane names that lane;
- a lane of the road the path comes from that arrives at the junction with no path of its own gets one: a copy of
  that path, starting at the lane and blending into the same lane (a merge), with a connection in the junction;
- the road joined keeps its lanes: those opening from nothing still do.
"""

from __future__ import annotations

import copy
import math
import shutil
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

import numpy as np

from .apart import _offset_plus
from .xodr_lanes import cubic, read_lanes, records, reference

FULL = 3.0  # a lane at least this wide is a full lane, m
NARROW = 0.3  # a lane narrower than this at its end has ended, m
LANE_TYPES = ("driving", "restricted", "bidirectional")


def _lane_el(road, lane_id):
    for ln in road.findall("lanes/laneSection/*/lane"):
        if ln.get("id") == str(lane_id):
            return ln
    return None


def _set_link(lane_el, tag, lane_id):
    link = lane_el.find("link")
    if link is None:
        link = ET.Element("link")
        lane_el.insert(0, link)
    for e in link.findall(tag):
        link.remove(e)
    e = ET.Element(tag, {"id": str(lane_id)})
    if tag == "predecessor":
        link.insert(0, e)
    else:
        link.append(e)


def _set_width(lane_el, width):
    """One width record, the same all along."""
    old = lane_el.findall("width")
    at = list(lane_el).index(old[0]) if old else len(list(lane_el))
    for e in old:
        lane_el.remove(e)
    lane_el.insert(at, ET.Element("width", {"sOffset": "0", "a": f"{width:.16e}", "b": "0", "c": "0", "d": "0"}))


def _centre(road, lane_id, s):
    """x, y of a lane's centre at s, and the road's heading there (from the reference line, laneOffset and the
    widths of the lanes from the centre out to it; one lane section, as RoadRunner writes)."""
    x, y, h = reference(road, np.array([s]))
    t = float(cubic(sorted(records(road.findall("lanes/laneOffset"), "sabcd")), np.array([s]))[0])
    sec = road.find("lanes/laneSection")
    side, sign = ("right", -1) if lane_id < 0 else ("left", 1)
    for ln in sorted(sec.findall(f"{side}/lane"), key=lambda e: abs(int(e.get("id")))):
        recs = [(float(sec.get("s")) + r[0],) + r[1:] for r in records(ln.findall("width"), ("sOffset", "a", "b", "c", "d"))]
        w = float(cubic(recs, np.array([s]))[0])
        if int(ln.get("id")) == lane_id:
            t += sign * w / 2
            break
        t += sign * w
    n = np.array([-math.sin(h[0]), math.cos(h[0])])
    return np.array([x[0], y[0]]) + n * t, float(h[0])


def join_merges(src: str, dst: str) -> dict:
    """The .xodr src with RoadRunner's pinched merges joined (see the module text), as dst. Returns counts; dst is
    src unchanged when there was none."""
    tree = ET.parse(src)
    root = tree.getroot()
    roads = {r.get("id"): r for r in root.findall("road")}
    junctions = {j.get("id"): j for j in root.findall("junction")}
    by_road = defaultdict(list)
    for ln in read_lanes(src, step=0.25, types=LANE_TYPES):
        by_road[ln.road].append(ln)
    # a new road takes an id no road, junction, signal or controller has
    next_road = max(int(e.get("id")) for tag in ("road", "junction", "signal", "controller") for e in root.iter(tag)
                    if (e.get("id") or "").isdigit()) + 1
    report = Counter()
    report["largest sideways blend m"] = 0.0
    report["largest gap along the lane left m"] = 0.0
    for pid in [r for r in roads if roads[r].get("junction", "-1") != "-1"]:
        P = roads[pid]
        for pl in by_road.get(pid, []):
            fwd = pl.lane_id < 0                          # driven with the road's s
            w_start, w_end = (pl.width[0], pl.width[-1]) if fwd else (pl.width[-1], pl.width[0])
            lane_el = _lane_el(P, pl.lane_id)
            after_tag = "successor" if fwd else "predecessor"
            if not (w_end < NARROW and w_start >= FULL) or lane_el is None or lane_el.find(f"link/{after_tag}") is not None:
                continue
            report["paths narrowing to nothing"] += 1
            end_link = P.find(f"link/{after_tag}")
            start_link = P.find("link/predecessor" if fwd else "link/successor")
            if end_link is None or end_link.get("elementType") != "road" or end_link.get("elementId") not in roads:
                report["left: not leading into a road"] += 1
                continue
            sid, s_from_start = end_link.get("elementId"), end_link.get("contactPoint") == "start"
            at = 0 if s_from_start else -1
            end_pt = pl.xy[-1] if fwd else pl.xy[0]
            full = [o for o in by_road.get(sid, []) if (o.lane_id < 0) == s_from_start and o.width[at] >= FULL]
            if not full:
                report["left: no full lane to run into"] += 1
                continue
            target = min(full, key=lambda o: float(np.hypot(*(o.xy[at] - end_pt))))
            goal = target.xy[at]
            # the path keeps its full width, then its lane is moved sideways, by a blend along it, onto that lane
            _set_width(lane_el, float(w_start))
            length = float(P.get("length"))
            s_end, s_begin = (length, 0.0) if fwd else (0.0, length)
            end_now, heading = _centre(P, pl.lane_id, s_end)
            normal = np.array([-math.sin(heading), math.cos(heading)])
            tangent = np.array([math.cos(heading), math.sin(heading)])
            side = float((goal - end_now) @ normal)
            _offset_plus(P, [0.0, length], [0.0, side] if fwd else [side, 0.0])
            _set_link(lane_el, after_tag, target.lane_id)
            report["merges joined"] += 1
            report["largest sideways blend m"] = max(report["largest sideways blend m"], round(abs(side), 2))
            report["largest gap along the lane left m"] = max(report["largest gap along the lane left m"],
                                                             round(abs(float((goal - end_now) @ tangent)), 2))
            # the lanes of the road it comes from with no path into this junction get one, into the same lane
            if start_link is None or start_link.get("elementType") != "road" or start_link.get("elementId") not in roads:
                continue
            rid, r_at_end = start_link.get("elementId"), start_link.get("contactPoint") == "end"
            R, J = roads[rid], junctions.get(P.get("junction"))
            if J is None:
                continue
            from_tag = "predecessor" if fwd else "successor"
            from_link = lane_el.find(f"link/{from_tag}")
            if from_link is None:
                continue
            p_from = int(from_link.get("id"))
            linked = {int(ll.get("from")) for c in J.findall("connection") if c.get("incomingRoad") == rid
                      for ll in c.findall("laneLink")}
            arriving = [int(e.get("id")) for e in R.findall("lanes/laneSection/*/lane")
                        if e.get("type") in LANE_TYPES and int(e.get("id")) != 0 and (int(e.get("id")) < 0) == r_at_end]
            con = next((c for c in J.findall("connection") if c.get("connectingRoad") == pid), None)
            r_s = float(R.get("length")) if r_at_end else 0.0
            from_xy, _ = _centre(R, p_from, r_s)
            start_xy, h0 = _centre(P, pl.lane_id, s_begin)
            n0 = np.array([-math.sin(h0), math.cos(h0)])
            for lid in sorted(set(arriving) - linked, key=abs):
                lane_xy, _ = _centre(R, lid, r_s)
                shift0 = float((lane_xy - from_xy) @ n0)
                new_id = str(next_road)
                next_road += 1
                P2 = copy.deepcopy(P)
                P2.set("id", new_id)
                P2.set("name", f"Road {new_id}")
                _offset_plus(P2, [0.0, length], [shift0, 0.0] if fwd else [0.0, shift0])
                lane2 = _lane_el(P2, pl.lane_id)
                arriving_lane = next((o for o in by_road.get(rid, []) if o.lane_id == lid), None)
                width = float(arriving_lane.width[-1 if r_at_end else 0]) if arriving_lane is not None else 0.0
                _set_width(lane2, width if width >= FULL else float(w_start))
                _set_link(lane2, from_tag, lid)
                _set_link(lane2, after_tag, target.lane_id)
                root.insert(list(root).index(P) + 1, P2)
                ids = [int(c.get("id")) for c in J.findall("connection") if (c.get("id") or "").isdigit()]
                c2 = ET.SubElement(J, "connection", {"id": str(max(ids, default=-1) + 1), "incomingRoad": rid,
                                                     "connectingRoad": new_id,
                                                     "contactPoint": con.get("contactPoint") if con is not None else
                                                     ("start" if fwd else "end")})
                ET.SubElement(c2, "laneLink", {"from": str(lid), "to": str(pl.lane_id)})
                report["paths added for lanes with none"] += 1
    out = dict(report)
    if out.get("merges joined"):
        tree.write(dst, encoding="UTF-8", xml_declaration=True)
    elif dst != src:
        shutil.copyfile(src, dst)
    return out
