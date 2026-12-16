"""
File: generation/roadrunner/osm_clip.py

Purpose:
- The downloaded OSM cut to the area a build asked for, for RoadRunner to
  import. Overpass answers with whole ways, so a road crossing the edge of the
  box arrives entire (on College Park, 7.4 % of the nodes were outside, the
  furthest 1.07 km out). netconvert trims those itself (--keep-edges.in-geo-boundary,
  build.bbox_clip_options); RoadRunner imports whatever the file holds.

Each way keeps its nodes from one before its first node inside the box to one
after its last, so a road crossing the edge still reaches it; a way with no
node inside goes. Nodes no kept way uses go, and so does a relation left
without a member. Ids and tags are not changed, so OSM turn restrictions still
name their ways.

No tag is changed: the OSM goes to RoadRunner as it is tagged, right or wrong
(since 2026-11-04). A two-way road tagged with one lane got two for a few
hours that day (two_way_single_lanes) and was put back: RoadRunner draws such a
way as one lane of type bidirectional joined to nothing, so College Park's
Metzerott Road (way 696037411, between two-lane pieces) is a 1.4 m road standing
alone, with a dead end on either side, in RoadRunner and in SUMO alike.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET


def clip_osm(src: str, dst: str, bbox) -> dict:
    """Write src cut to bbox (west, south, east, north) as dst; returns counts."""
    west, south, east, north = bbox
    tree = ET.parse(src)
    root = tree.getroot()
    nodes = {n.get("id"): n for n in root.findall("node")}
    inside = {i for i, n in nodes.items()
              if west <= float(n.get("lon")) <= east and south <= float(n.get("lat")) <= north}
    report = {"ways in": 0, "ways kept": 0, "ways trimmed": 0, "nodes in": len(nodes), "nodes kept": 0,
              "relations dropped": 0}
    used: set[str] = set()
    for way in root.findall("way"):
        report["ways in"] += 1
        nds = way.findall("nd")
        hits = [k for k, nd in enumerate(nds) if nd.get("ref") in inside]
        if not hits:
            root.remove(way)
            continue
        first, last = max(hits[0] - 1, 0), min(hits[-1] + 1, len(nds) - 1)
        if first > 0 or last < len(nds) - 1:
            report["ways trimmed"] += 1
            for nd in nds[:first] + nds[last + 1:]:
                way.remove(nd)
        used.update(nd.get("ref") for nd in nds[first:last + 1])
        report["ways kept"] += 1
    for i, node in nodes.items():
        if i not in used:
            root.remove(node)
    report["nodes kept"] = len(used)
    kept_ways = {w.get("id") for w in root.findall("way")}
    for rel in root.findall("relation"):
        for m in list(rel.findall("member")):
            gone = (m.get("type") == "node" and m.get("ref") not in used) or \
                   (m.get("type") == "way" and m.get("ref") not in kept_ways)
            if gone:
                rel.remove(m)
        roles = {m.get("role") for m in rel.findall("member")}
        tags = {t.get("k"): t.get("v") for t in rel.findall("tag")}
        if not rel.findall("member") or (tags.get("type") == "restriction" and not {"from", "to", "via"} <= roles):
            root.remove(rel)
            report["relations dropped"] += 1
    bounds = root.find("bounds")
    if bounds is not None:
        bounds.attrib.update(minlat=f"{south:.7f}", minlon=f"{west:.7f}", maxlat=f"{north:.7f}", maxlon=f"{east:.7f}")
    tree.write(dst, encoding="UTF-8", xml_declaration=True)
    return report
