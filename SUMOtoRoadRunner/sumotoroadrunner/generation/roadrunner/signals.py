"""
File: generation/roadrunner/signals.py

Purpose:
- SUMO's traffic lights put into the .xodr as OpenDRIVE signals (step 10 of the build), so that RoadRunner's
  scene has a light where SUMO has one. RoadRunner's OSM import places no signals; SUMO's
  lights come from the OSM (osm_info.py, step 8).

    add_signals(xodr_in, net_path, xodr_out) -> counts
    strip_signals(xodr_path) -> how many signals and controllers were taken out

One light per approach: for every SUMO edge whose lanes a traffic light controls, one signal on its .xodr road
where those lanes stop (0.5 m before the end of SUMO's lanes, which is the road's end at a junction and the split
point where SUMO cut the road for a light part way along it), on the right-hand edge as the cars come (0.5 m
outside the road's outermost lane). Type 1000001, the three-light signal: RoadRunner's asset table
(Project/OpenDriveAssetData.xml) gives it its signal model. The signal itself
is valid for lane 0 and a signalReference beside it names the lanes the light controls, as RoadRunner writes its
own: RoadRunner drops, without a word, a signal whose own validity names lanes (development check rr_signals_2611031:
22 of 22 such signals lost; with lane 0, 22 of 22 kept). A signal for traffic running with s ('+') is turned by
hOffset = pi, again as RoadRunner writes its own: with hOffset 0 RoadRunner turned all
18 such signals round and exported them as '-'; with pi it kept all of them, and a '-' given pi was turned round.
Its name is the SUMO program, and userData lists the program's link indices it shows and the SUMO edge, so a
later step can tie each light to SUMO's states. One OpenDRIVE controller per SUMO program groups its signals, and each junction
the lights stand at names that controller. No timing is written: OpenDRIVE has none, and SUMO runs its lights
actuated (README, "Traffic signal policy").
"""

from __future__ import annotations

import math
import shutil
import xml.etree.ElementTree as ET
from collections import defaultdict

import numpy as np

from .xodr_lanes import cubic, records, reference

SIGNAL_TYPE = "1000001"
# the size RoadRunner writes for its Signal_3Light_Post01 model
SIGNAL_HEIGHT, SIGNAL_WIDTH = 1.1595988869667053, 0.52492314245162142
BEFORE_END_M = 0.5
OUTSIDE_M = 0.5
# a stop this close to the road's end is at the junction there
AT_END_M = 1.0
# where <signals> may go in a road: after these children (OpenDRIVE 1.4's order)
BEFORE_SIGNALS = ("link", "type", "planView", "elevationProfile", "lateralProfile", "lanes", "objects")


def _side_edge(road, s: float, side: str) -> float:
    """t of the outer edge of all the road's lanes on one side ('right' or 'left') at s."""
    offset = float(cubic(records(road.findall("./lanes/laneOffset"), "sabcd"), np.array([s]))[0])
    sections = road.findall("./lanes/laneSection")
    starts = [float(sec.get("s")) for sec in sections]
    k = max([i for i, s0 in enumerate(starts) if s0 <= s + 1e-9] or [0])
    total = 0.0
    for lane in sections[k].findall(f"./{side}/lane"):
        widths = [tuple(float(w.get(key)) for key in ("sOffset", "a", "b", "c", "d")) for w in lane.findall("width")]
        if widths:
            total += float(cubic(widths, np.array([s - starts[k]]))[0])
    return offset - total if side == "right" else offset + total


def _approaches(net_path: str) -> tuple[dict, int]:
    """(program, SUMO edge) -> its .xodr road and side, the .xodr lanes the program controls there, its link indices
    and where those SUMO lanes end (in the .xodr's frame), from SUMO's controlled connections and each lane's
    origId ('<road>_<lane>'); and the connections with no origId."""
    root = ET.parse(net_path).getroot()
    location = root.find("location")
    shift = np.array([float(v) for v in (location.get("netOffset") if location is not None else "0,0").split(",")])
    origin, lane_end = {}, {}
    for edge in root.findall("edge"):
        if edge.get("function") == "internal":
            continue
        for lane in edge.findall("lane"):
            param = lane.find("param[@key='origId']")
            if param is not None and param.get("value"):
                origin[lane.get("id")] = param.get("value").split()[-1]
                last = lane.get("shape").split()[-1].split(",")
                lane_end[lane.get("id")] = np.array([float(last[0]), float(last[1])]) - shift
    out = defaultdict(lambda: {"lanes": set(), "links": set(), "ends": []})
    unmatched = 0
    for con in root.findall("connection"):
        tl = con.get("tl")
        if not tl:
            continue
        lid = f"{con.get('from')}_{con.get('fromLane')}"
        road, _, lane = origin.get(lid, "").rpartition("_")
        if not road or not lane.lstrip("-").isdigit() or int(lane) == 0:
            unmatched += 1
            continue
        approach = out[(tl, con.get("from"))]
        approach["road"], approach["side"] = road, ("right" if int(lane) < 0 else "left")
        approach["lanes"].add(int(lane))
        approach["links"].add(int(con.get("linkIndex")))
        approach["ends"].append(lane_end[lid])
    return out, unmatched


def _stop_s(road, ends) -> float:
    """s on the road's reference line nearest to where the SUMO lanes stop (the middle of their ends)."""
    length = float(road.get("length"))
    s = np.append(np.arange(0.0, length, 0.25), length)
    x, y, _ = reference(road, s)
    target = np.mean(ends, axis=0)
    return float(s[np.argmin(np.hypot(x - target[0], y - target[1]))])


def _next_id(root) -> int:
    ids = [e.get("id") for tag in ("road", "junction", "controller") for e in root.iter(tag)]
    ids += [e.get("id") for e in root.iter("signal")]
    return max([int(i) for i in ids if i and i.isdigit()] or [0]) + 1


def add_signals(src: str, net_path: str, dst: str) -> dict:
    """Signals and controllers for SUMO's traffic lights (see the module text) from src into dst. Returns counts;
    dst is src unchanged when SUMO has no traffic light."""
    approaches, unmatched = _approaches(net_path)
    tree = ET.parse(src)
    root = tree.getroot()
    roads = {road.get("id"): road for road in root.findall("road")}
    junctions = {j.get("id"): j for j in root.findall("junction")}
    next_id = _next_id(root)
    signals_of = defaultdict(list)
    junctions_of = defaultdict(set)
    out = {"programs": len({k[0] for k in approaches}), "approaches": len(approaches), "signals": 0,
           "links shown": sum(len(a["links"]) for a in approaches.values()),
           "connections with no .xodr lane": unmatched, "approaches on no .xodr road": 0,
           "signals part way along a road": 0, "controllers": 0}
    for (tl, sumo_edge), approach in sorted(approaches.items()):
        rid, side = approach["road"], approach["side"]
        road = roads.get(rid)
        if road is None:
            out["approaches on no .xodr road"] += 1
            continue
        length = float(road.get("length"))
        # right lanes run with s, left lanes against it: the light stands just before the stop either way
        stop = _stop_s(road, approach["ends"])
        s = min(max(stop - BEFORE_END_M if side == "right" else stop + BEFORE_END_M, 0.0), length)
        at_end = (length - stop if side == "right" else stop) <= AT_END_M
        out["signals part way along a road"] += not at_end
        edge = _side_edge(road, s, side)
        t = edge - OUTSIDE_M if side == "right" else edge + OUTSIDE_M
        holder = road.find("signals")
        if holder is None:
            holder = ET.Element("signals")
            children = list(road)
            at = max([i + 1 for i, c in enumerate(children) if c.tag in BEFORE_SIGNALS] or [len(children)])
            road.insert(at, holder)
        sid = str(next_id)
        next_id += 1
        lanes = sorted(approach["lanes"])
        orientation = "+" if side == "right" else "-"
        signal = ET.SubElement(holder, "signal", {
            "s": f"{s:.4f}", "t": f"{t:.4f}", "id": sid, "name": tl, "dynamic": "yes", "orientation": orientation,
            "zOffset": "0", "country": "OpenDRIVE", "type": SIGNAL_TYPE, "subtype": "-1", "value": "-1",
            "text": "", "hOffset": repr(math.pi) if orientation == "+" else "0", "pitch": "0", "roll": "0",
            "height": repr(SIGNAL_HEIGHT), "width": repr(SIGNAL_WIDTH)})
        ET.SubElement(signal, "validity", {"fromLane": "0", "toLane": "0"})
        ET.SubElement(signal, "userData", {"code": "sumoTrafficLight", "value": tl})
        ET.SubElement(signal, "userData", {"code": "sumoLinkIndices",
                                           "value": " ".join(str(i) for i in sorted(approach["links"]))})
        ET.SubElement(signal, "userData", {"code": "sumoEdge", "value": sumo_edge})
        reference_ = ET.SubElement(holder, "signalReference", {"id": sid, "s": f"{s:.4f}", "t": "0",
                                                               "orientation": orientation})
        ET.SubElement(reference_, "validity", {"fromLane": str(lanes[0]), "toLane": str(lanes[-1])})
        signals_of[tl].append(sid)
        # a light part way along a road (where SUMO cut it) stands at no .xodr junction
        link = road.find(f"link/{'successor' if side == 'right' else 'predecessor'}") if at_end else None
        if link is not None and link.get("elementType") == "junction" and link.get("elementId") in junctions:
            junctions_of[tl].add(link.get("elementId"))
        out["signals"] += 1
    if not out["signals"]:
        if dst != src:
            shutil.copyfile(src, dst)
        return out
    first_junction = root.find("junction")
    at = list(root).index(first_junction) if first_junction is not None else len(root)
    for tl, sids in sorted(signals_of.items()):
        cid = str(next_id)
        next_id += 1
        controller = ET.Element("controller", {"id": cid, "name": tl})
        for sid in sids:
            ET.SubElement(controller, "control", {"signalId": sid, "type": SIGNAL_TYPE})
        root.insert(at, controller)
        at += 1
        for jid in sorted(junctions_of[tl]):
            ET.SubElement(junctions[jid], "controller", {"id": cid, "type": "0"})
        out["controllers"] += 1
    out["junctions with a controller"] = len({j for js in junctions_of.values() for j in js})
    tree.write(dst, encoding="UTF-8", xml_declaration=True)
    return out


def strip_signals(path: str) -> int:
    """Take the signals and controllers out of an .xodr, in place. The file netconvert reads must have none: SUMO's
    lights come from the OSM (step 8), and netconvert would add its own for OpenDRIVE signals."""
    tree = ET.parse(path)
    root = tree.getroot()
    removed = 0
    for road in root.findall("road"):
        for holder in road.findall("signals"):
            removed += len(holder.findall("signal"))       # signal references go with them
            road.remove(holder)
    for controller in root.findall("controller"):
        root.remove(controller)
        removed += 1
    for junction in root.findall("junction"):
        for controller in junction.findall("controller"):
            junction.remove(controller)
    if removed:
        tree.write(path, encoding="UTF-8", xml_declaration=True)
    return removed
