"""
File: generation/xodr_paths.py

Purpose:
- Every junction path of the .xodr drawn the way the SUMO network draws it, so
  the .xodr and the .net.xml are the same network inside junctions as well
  (SUMOtoRoadRunner).
- Reading and writing a .xodr without losing netconvert's header comment or
  the geo reference's CDATA.

Why:
- netconvert draws each connecting road as one cubic curve, with the lanes of
  one SUMO internal edge side by side in it. SUMO draws every internal lane on
  its own, as a polyline, and its lanes need not be side by side. Measured on
  College Park's major roads (build 2610221237, network and .xodr written in
  one run): 828 of 7,271 paths lay more than 0.5 m from their SUMO lane, 155
  of them more than 2 m, and the Calvert Road turnaround, 7 m in SUMO, was a
  93 m loop in the .xodr.

What:
- Each SUMO connection becomes one connecting road with one lane. Its
  reference line is the SUMO internal lane itself - the shape's points joined
  by straight lines, followed by the second internal lane of a turn that waits
  inside the junction - and a laneOffset of half the lane's width centres the
  lane on it. Width and speed are the SUMO lane's, height its z.
- The road's links, its lane's links and the junction's connections are
  SUMO's connections. The plain roads and everything else are not touched.
- The road keeps netconvert's name for it, the SUMO internal edge, and names
  its SUMO internal lane in <userData code="sumoId">, as a plain road names
  its edge.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.sax.saxutils import unescape

DEFAULT_LANE_WIDTH = 3.2      # SUMO's, for a lane the .net.xml gives no width
MIN_STEP_M = 0.001            # shape points closer than this are one point

_GEO_REFERENCE = re.compile(r"<geoReference>(.*?)</geoReference>", re.S)


def read_xodr(xodr_path: str):
    """(head, root): everything netconvert wrote before <OpenDRIVE> - the declaration and
    the comment with the configuration that made the file - and the parsed rest."""
    with open(xodr_path, encoding="utf-8") as handle:
        text = handle.read()
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    parser.feed(text)
    return text[:text.index("<OpenDRIVE")], parser.close()


def write_xodr(xodr_path: str, head: str, root) -> None:
    """Write root back under head, laid out as netconvert lays it out, the geo reference
    in its CDATA again."""
    ET.indent(root, space="    ")
    body = ET.tostring(root, encoding="unicode").replace(" />", "/>")
    body = _GEO_REFERENCE.sub(lambda m: f"<geoReference><![CDATA[{unescape(m.group(1))}]]></geoReference>",
                              body, count=1)
    with open(xodr_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(head + body + "\n")


@dataclass
class _Path:
    """One SUMO connection and the internal lane(s) it runs on."""
    frm: str
    from_lane: int
    to: str
    to_lane: int
    via: str                  # the first internal lane
    points: list              # [(x, y, z)], the second internal lane appended
    width: float
    speed: float
    parts: int                # internal lanes: 2 for a turn that waits inside the junction

    @property
    def internal_edge(self) -> str:
        return self.via.rsplit("_", 1)[0]


def _points(shape: str) -> list[tuple[float, float, float]]:
    out = []
    for item in shape.split():
        values = [float(v) for v in item.split(",")]
        out.append((values[0], values[1], values[2] if len(values) > 2 else 0.0))
    return out


def _distance(a, b) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def sumo_paths(net_path: str) -> tuple[dict[str, int], list[_Path] | None]:
    """Each edge's lane count, and the network's junction paths, one per connection.

    The paths are None for a network built without internal lanes: there is
    nothing to draw them from.
    """
    root = ET.parse(net_path).getroot()
    lane_count: dict[str, int] = {}
    lanes: dict[str, ET.Element] = {}
    for edge in root.findall("edge"):
        lane_count[edge.get("id")] = len(edge.findall("lane"))
        for lane in edge.findall("lane"):
            lanes[lane.get("id")] = lane
    # A turn that waits inside the junction runs on two internal lanes; the
    # first one's connection names the second.
    second = {f"{c.get('from')}_{c.get('fromLane')}": c.get("via")
              for c in root.findall("connection") if c.get("from").startswith(":") and c.get("via")}
    paths: list[_Path] = []
    for c in root.findall("connection"):
        if c.get("from").startswith(":"):
            continue
        if not c.get("via"):
            return lane_count, None
        chain = [c.get("via")]
        while chain[-1] in second:
            chain.append(second[chain[-1]])
        points: list[tuple[float, float, float]] = []
        for part in chain:
            for point in _points(lanes[part].get("shape")):
                if not points or _distance(points[-1], point) >= MIN_STEP_M:
                    points.append(point)
        first = lanes[chain[0]]
        paths.append(_Path(c.get("from"), int(c.get("fromLane")), c.get("to"), int(c.get("toLane")),
                           chain[0], points, float(first.get("width", DEFAULT_LANE_WIDTH)),
                           float(first.get("speed")), len(chain)))
    return lane_count, paths


def _number(value: float, places: int = 8) -> str:
    return f"{value:.{places}f}"


def _path_road(road_id: str, junction: str, path: _Path, from_road: str, to_road: str,
               from_lane_id: int, to_lane_id: int) -> ET.Element:
    """A connecting road with one lane, laid out the way netconvert writes a road."""
    points = path.points
    if len(points) < 2:                     # a path of no length still needs a direction
        x, y, z = points[0]
        points = [points[0], (x + 0.01, y, z)]
    steps = [_distance(a, b) for a, b in zip(points, points[1:])]
    road = ET.Element("road", {"name": path.internal_edge, "length": _number(sum(steps)),
                               "id": road_id, "junction": junction})
    link = ET.SubElement(road, "link")
    ET.SubElement(link, "predecessor", {"elementType": "road", "elementId": from_road, "contactPoint": "end"})
    ET.SubElement(link, "successor", {"elementType": "road", "elementId": to_road, "contactPoint": "start"})
    ET.SubElement(road, "type", {"s": "0", "type": "town"})
    plan = ET.SubElement(road, "planView")
    elevation = ET.SubElement(road, "elevationProfile")
    flat = all(point[2] == 0.0 for point in points)
    s = 0.0
    for (x0, y0, z0), (x1, y1, z1), step in zip(points, points[1:], steps):
        geometry = ET.SubElement(plan, "geometry", {
            "s": _number(s), "x": _number(x0), "y": _number(y0),
            "hdg": _number(math.atan2(y1 - y0, x1 - x0)), "length": _number(step)})
        ET.SubElement(geometry, "line")
        if not flat:
            ET.SubElement(elevation, "elevation", {"s": _number(s), "a": _number(z0),
                                                   "b": _number((z1 - z0) / step), "c": "0", "d": "0"})
        s += step
    if flat:
        ET.SubElement(elevation, "elevation", {"s": "0", "a": "0.00", "b": "0", "c": "0", "d": "0"})
    ET.SubElement(road, "lateralProfile")
    lanes = ET.SubElement(road, "lanes")
    # The reference line is the lane's centre, so the lane's left edge - the
    # centre lane - is half a width to the left of it.
    ET.SubElement(lanes, "laneOffset", {"s": "0", "a": _number(path.width / 2), "b": "0", "c": "0", "d": "0"})
    section = ET.SubElement(lanes, "laneSection", {"s": "0"})
    centre = ET.SubElement(ET.SubElement(section, "center"), "lane", {"id": "0", "type": "none", "level": "true"})
    ET.SubElement(centre, "link")
    ET.SubElement(centre, "roadMark", {"sOffset": "0", "type": "none", "weight": "standard",
                                       "color": "standard", "width": "0.00"})
    lane = ET.SubElement(ET.SubElement(section, "right"), "lane", {"id": "-1", "type": "driving", "level": "true"})
    lane_link = ET.SubElement(lane, "link")
    ET.SubElement(lane_link, "predecessor", {"id": str(from_lane_id)})
    ET.SubElement(lane_link, "successor", {"id": str(to_lane_id)})
    ET.SubElement(lane, "width", {"sOffset": "0", "a": _number(path.width, 2), "b": "0", "c": "0", "d": "0"})
    ET.SubElement(lane, "roadMark", {"sOffset": "0", "type": "none", "weight": "standard",
                                     "color": "standard", "width": "0.00"})
    ET.SubElement(lane, "speed", {"sOffset": "0", "max": _number(path.speed, 2)})
    ET.SubElement(road, "objects")
    ET.SubElement(road, "signals")
    ET.SubElement(road, "userData", {"code": "sumoId", "value": path.via})
    return road


def redraw_junction_paths(xodr_path: str, net_path: str) -> dict:
    """Draw every junction path of the .xodr as its SUMO internal lane. Returns a summary.

    The summary says how many paths were drawn ("redrawn"), how many
    connecting roads netconvert had written for them ("roads_before") and why
    nothing was done, if nothing was ("reason"). The file is left as it was
    unless every SUMO connection can be placed: its incoming and outgoing roads
    found by their sumoId, its junction by netconvert's connecting road of the
    same internal edge.
    """
    lane_count, paths = sumo_paths(net_path)
    if paths is None:
        return {"redrawn": 0, "reason": "the SUMO network has no internal lanes to draw the paths from"}
    head, root = read_xodr(xodr_path)
    road_of: dict[str, str] = {}            # SUMO edge -> plain road id
    junction_of: dict[str, str] = {}        # SUMO internal edge -> .xodr junction id
    old_paths: list[ET.Element] = []
    for road in root.findall("road"):
        if road.get("junction", "-1") == "-1":
            edge = next((u.get("value") for u in road.findall("userData") if u.get("code") == "sumoId"), None)
            if edge is not None:
                if edge in road_of:
                    return {"redrawn": 0, "reason": f"SUMO edge {edge} is more than one road in the .xodr"}
                road_of[edge] = road.get("id")
        else:
            old_paths.append(road)
            junction_of.setdefault(road.get("name") or "", road.get("junction"))
    unplaced = [p for p in paths if p.frm not in road_of or p.to not in road_of
                or p.internal_edge not in junction_of]
    if unplaced:
        first = unplaced[0]
        return {"redrawn": 0, "reason": f"{len(unplaced)} SUMO connections have no place in the .xodr, "
                                        f"the first {first.frm} -> {first.to} via {first.via}"}

    numbers = [int(road.get("id")) for road in root.findall("road")
               if road.get("junction", "-1") == "-1" and (road.get("id") or "").isdigit()]
    next_id = max(numbers, default=0) + 1
    children = list(root)
    at = children.index(old_paths[0]) if old_paths else next(
        (k for k, child in enumerate(children) if child.tag in ("controller", "junction")), len(children))
    for road in old_paths:
        root.remove(road)
    connections: dict[str, list[ET.Element]] = {}
    for k, path in enumerate(paths):
        road_id = str(next_id + k)
        junction = junction_of[path.internal_edge]
        from_lane_id = -(lane_count[path.frm] - path.from_lane)
        to_lane_id = -(lane_count[path.to] - path.to_lane)
        root.insert(at + k, _path_road(road_id, junction, path, road_of[path.frm], road_of[path.to],
                                       from_lane_id, to_lane_id))
        connection = ET.Element("connection", {"id": "", "incomingRoad": road_of[path.frm],
                                               "connectingRoad": road_id, "contactPoint": "start"})
        ET.SubElement(connection, "laneLink", {"from": str(from_lane_id), "to": "-1"})
        connections.setdefault(junction, []).append(connection)
    for junction in root.findall("junction"):
        for old in junction.findall("connection"):
            junction.remove(old)
        for k, connection in enumerate(connections.get(junction.get("id"), [])):
            connection.set("id", str(k))
            junction.insert(k, connection)
    write_xodr(xodr_path, head, root)
    return {"redrawn": len(paths), "roads_before": len(old_paths),
            "two_part": sum(1 for p in paths if p.parts > 1)}


def junction_path_report_lines(summary: dict) -> list[str]:
    """What the build says about the junction paths."""
    if not summary.get("redrawn"):
        return [f"  Left as netconvert drew them: {summary.get('reason', 'nothing to do')}."]
    return [
        f"  Junction paths drawn as SUMO draws them : {summary['redrawn']:,}"
        f" ({summary['two_part']:,} of them turns that wait inside the junction, on two internal lanes)",
        f"  netconvert had drawn them as {summary['roads_before']:,} connecting roads, each one curve"
        " with its lanes side by side.",
        "  Each is now one connecting road on its SUMO internal lane, point by point; plain roads are unchanged.",
    ]
