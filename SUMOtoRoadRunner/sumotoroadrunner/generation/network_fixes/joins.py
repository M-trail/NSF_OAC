"""
File: generation/network_fixes/joins.py

Purpose:
- Step 2 of the network fixes (fix_for_3d): junctions so close that their
  lanes lie on each other are joined into one, by a node file of
  <join nodes="..."/> that every later conversion of the build is given.

Which junctions:
- Two junctions joined by a road shorter than SHORT_M, whose centres are no
  more than MAX_APART_M apart, when the overlap survey shows that
  - paths of the two junctions lie on each other, or
  - a path of one lies on that short road, or
  - two roads lying side by side end (start) at the two junctions - a merge
    (diverge) split over two junctions.
- netconvert's own --junctions.join never considered these: on College Park
  the signal at 393494519 and the node 50520056 are 4.1 m apart, and
  --verbose shows them never weighed.
- The trip check then puts back, one at a time, a join that changes where
  traffic can go. On College Park 7 were found and 1 put back
  (3740866827 + 50855193, which lost the median turn 432451358#0 ->
  469183490 -> 370380675).
- A junction netconvert makes while converting - ramps.guess's
  "<edge>-AddedOnRampNode" - cannot be joined: the node file is read before it
  exists, and netconvert stops ("Unknown junction ... in join-cluster"). Such a
  pair is left as it is. Measured on Arlington, Virginia: 3 of them.
"""

from __future__ import annotations

import collections
import re
import xml.etree.ElementTree as ET

SHORT_M = 5.0
MIN_AREA_M2 = 1.0
MAX_APART_M = 35.0      # junction centres further apart than this would make one junction too big


def find_joins(net_path: str, joins_path: str, overlap_rows: list[dict]) -> list[list[str]]:
    """The junctions to join, each as the sorted OSM nodes it is made of (a joined cluster is
    looked up in the build's .joins.nod.xml)."""
    net = ET.parse(net_path).getroot()
    cluster_members = {}
    for j in ET.parse(joins_path).getroot().findall("join"):
        nodes = j.get("nodes").split()
        cluster_members["cluster_" + "_".join(nodes)] = nodes
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    centre = {j.get("id"): j for j in net.findall("junction")}
    short = collections.defaultdict(list)          # frozenset({a, b}) -> short roads between them
    for eid, e in edges.items():
        if float(e.find("lane").get("length")) < SHORT_M and e.get("from") != e.get("to"):
            short[frozenset((e.get("from"), e.get("to")))].append(eid)

    def junction(internal_edge):
        return internal_edge[1:].rsplit("_", 1)[0]

    def osm_nodes(j):
        """The OSM nodes junction j is made of, or None when it is not made of OSM nodes."""
        nodes = cluster_members.get(j, [j])
        return nodes if all(re.fullmatch(r"-?\d+", n) for n in nodes) else None

    area, kind = collections.defaultdict(float), {}
    for r in overlap_rows:
        key = tuple(sorted((r["lane_a"].rsplit("_", 1)[0], r["lane_b"].rsplit("_", 1)[0])))
        area[key] += float(r["area_m2"])
        kind[key] = r["kind"]

    joins = []
    for (a, b), m2 in area.items():
        if m2 < MIN_AREA_M2:
            continue
        k = kind[(a, b)]
        pair = None
        if k == "paths of two junctions":
            pair = frozenset((junction(a), junction(b)))
        elif k == "path on a road":
            path, road = (a, b) if a.startswith(":") else (b, a)
            ends = frozenset((edges[road].get("from"), edges[road].get("to")))
            if junction(path) in ends and road in short.get(ends, []):
                pair = ends
        elif k in ("merge", "diverge", "roads side by side"):
            for side in ("to", "from"):
                ends = frozenset((edges[a].get(side), edges[b].get(side)))
                if len(ends) == 2 and ends in short:
                    pair = ends
        if pair and pair in short:
            if any(osm_nodes(n) is None for n in pair):
                continue                          # made while converting: not there when the joins are read
            x = [tuple(float(centre[n].get(c)) for c in ("x", "y")) for n in pair]
            if ((x[0][0] - x[1][0]) ** 2 + (x[0][1] - x[1][1]) ** 2) ** 0.5 > MAX_APART_M:
                continue
            joins.append(pair)

    # pairs that share a junction become one cluster
    clusters = []
    for pair in joins:
        merged = [c for c in clusters if c & pair]
        for c in merged:
            clusters.remove(c)
        clusters.append(set(pair).union(*merged))
    return [sorted({n for j in c for n in osm_nodes(j)}) for c in clusters]


def write_joins(joins: list[list[str]], path: str) -> str:
    """A netconvert node file joining each group of OSM nodes into one junction."""
    root = ET.Element("nodes")
    for nodes in joins:
        ET.SubElement(root, "join", {"nodes": " ".join(nodes)})
    ET.indent(root, space="    ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path
