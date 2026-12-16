"""
File: generation/network_fixes/osm_import.py

Purpose:
- How netconvert's OSM import names the edges it makes of a way, for the edge
  patches of steps 6 and 9 (accel_lanes.py, steps.py).

Why:
- An edge file given beside an OSM file patches an edge by the name the import
  gave it. The import cuts a way at every inner node another road uses too (or
  the way itself again), and at a traffic light, and names the pieces
  <way>#0, <way>#1, ...; a way it does not cut keeps its own id. A patch naming
  an edge the import did not make is read as a new edge without nodes, and
  netconvert stops ("The from-node is not given for edge ..."). Seen on
  Arlington, Virginia; College Park's patched ways were never cut.
"""

from __future__ import annotations

from collections import Counter


def node_usage(osm) -> Counter:
    """How the import counts each node: once each time a road uses it, once more for a traffic light
    (highway=traffic_signals, or a signalled crossing, crossing=traffic_signals)."""
    usage = Counter()
    for w in osm.findall("way"):
        if any(t.get("k") == "highway" for t in w.findall("tag")):
            usage.update(nd.get("ref") for nd in w.findall("nd"))
    for n in osm.findall("node"):
        if any((t.get("k") == "highway" and "traffic_signal" in t.get("v", ""))
               or (t.get("k") == "crossing" and "traffic_signals" in t.get("v", "")) for t in n.findall("tag")):
            usage[n.get("id")] += 1
    return usage


def import_edges(way_id: str, refs: list[str], usage: Counter) -> list[tuple[str, int, int]]:
    """[(edge id, first node index, last node index)] for the edges the import makes of a way."""
    cuts = [0] + [i for i in range(1, len(refs) - 1) if usage[refs[i]] > 1] + [len(refs) - 1]
    if len(cuts) == 2:
        return [(way_id, 0, len(refs) - 1)]
    return [(f"{way_id}#{k}", cuts[k], cuts[k + 1]) for k in range(len(cuts) - 1)]
