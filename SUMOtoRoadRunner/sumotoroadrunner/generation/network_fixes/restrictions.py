"""
File: generation/network_fixes/restrictions.py

Purpose:
- Part of step 7 of the network fixes (fix_for_3d): the turns the OSM turn
  restrictions forbid that the network still has, removed from its
  connections.

Why:
- netconvert reads type=restriction relations but leaves out those it cannot
  place ("Ignoring restriction relation"): every one whose via is a way, and
  some at a node. On College Park two left turns across a median opening
  stayed open (relations 8421522 and 8421523); on Arlington a right turn onto
  South Glebe Road (8260185).

What:
- At a node: no_* forbids the from-road's turns onto the to-road there, only_*
  its other turns there. Over a way: the same for the via way's turns, but only
  when no road other than the from-road enters the via way - otherwise SUMO
  could not remove the turn without forbidding it to those roads too, and it
  is left and counted.
- Only connections cars may use; a restriction with except=*motorcar* or a
  time (restriction:conditional, day_on, hour_on) is skipped.
- Written as the road's connections without the forbidden turns, as steps 7
  and 8 write a road: netconvert drops a <delete> line at a joined junction
  (the right turn onto South Glebe Road stayed). The trip check of step 7 does
  not count the trips that went through them.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import defaultdict

from .merges import ways_of


def _members(net, joins_path: str) -> dict[str, set[str]]:
    """{OSM node: the junctions of the network it is part of} - joined clusters included."""
    members = defaultdict(set)
    for j in net.findall("junction"):
        if j.get("type") != "internal":
            members[j.get("id")].add(j.get("id"))
    for j in ET.parse(joins_path).getroot().findall("join"):
        nodes = j.get("nodes").split()
        members["cluster_" + "_".join(nodes)] |= set(nodes)
    ids = [j.get("id") for j in net.findall("junction") if j.get("type") != "internal"]
    for jid in ids:
        if jid.startswith("cluster_") and "_#" in jid:                # a long name netconvert shortened
            stem = jid[:jid.index("_#")]
            for name in list(members):
                if name != jid and name.startswith(stem) and not name.startswith(jid):
                    members[jid] |= members[name]
    junction_of = defaultdict(set)
    for jid in ids:
        for n in members.get(jid, {jid}):
            junction_of[n].add(jid)
    return junction_of


def forbidden_turns(net_path: str, osm_path: str, joins_path: str) -> tuple[set[tuple[str, str]], list[str]]:
    """({(from edge, to edge)} the OSM restrictions forbid that net_path has for cars, report lines)."""
    net = ET.parse(net_path).getroot()
    edges = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    way_edges = defaultdict(set)
    for eid, e in edges.items():
        for w in ways_of(e):
            way_edges[w].add(eid)
    nxt, prv = defaultdict(set), defaultdict(set)
    for c in net.findall("connection"):
        f, t = c.get("from"), c.get("to")
        cars = (c.get("allow") is None or "passenger" in c.get("allow")) and "passenger" not in (c.get("disallow") or "")
        if f in edges and t in edges and cars:
            nxt[f].add(t)
            prv[t].add(f)
    junction_of = _members(net, joins_path)
    forbidden, relations, shared = set(), 0, 0
    for _, rel in ET.iterparse(osm_path, events=("end",)):
        if rel.tag != "relation":
            continue
        t = {x.get("k"): x.get("v") for x in rel.findall("tag")}
        kind = t.get("restriction", "")
        member = defaultdict(list)
        for m in rel.findall("member"):
            member[m.get("role")].append((m.get("type"), m.get("ref")))
        rel.clear()
        if t.get("type") != "restriction" or not kind.startswith(("no_", "only_")) or "motorcar" in t.get("except", "") \
                or "day_on" in t or "hour_on" in t or not (member["from"] and member["to"] and member["via"]):
            continue
        frm, to = way_edges.get(member["from"][0][1], set()), way_edges.get(member["to"][0][1], set())
        bad = set()
        if member["via"][0][0] == "node":
            at = junction_of.get(member["via"][0][1], set())
            for f in (f for f in frm if edges[f].get("to") in at):
                ok = {x for x in to if edges[x].get("from") in at}
                if ok:
                    bad |= {(f, x) for x in (nxt[f] & ok if kind.startswith("no_") else nxt[f] - ok)}
        else:
            via = set().union(*(way_edges.get(r, set()) for _, r in member["via"]))
            if not via or not frm or not to or not any(prv[v] & frm for v in via):
                continue
            if set().union(*(prv[v] for v in via)) - via - frm:
                shared += 1
                continue
            for v in via:
                if nxt[v] & to:
                    bad |= {(v, x) for x in (nxt[v] & to if kind.startswith("no_") else nxt[v] - to - via)}
        if bad:
            relations += 1
            forbidden |= bad
    return forbidden, [f"  Turns the OSM turn restrictions forbid, removed: {len(forbidden)} (from {relations} "
                       f"restrictions); over a way other roads also enter, left as they are: {shared}"]


def without(net_path: str, forbidden: set[tuple[str, str]]) -> dict[str, list[str]]:
    """{road: all its connection lines in net_path but the forbidden turns} for each road with a forbidden turn;
    a connection's vehicle classes (allow, disallow) kept."""
    roads = {f for f, _ in forbidden}
    lines = defaultdict(list)
    for c in ET.parse(net_path).getroot().findall("connection"):
        f, t = c.get("from"), c.get("to")
        if f in roads and not t.startswith(":") and (f, t) not in forbidden:
            classes = "".join(f' {k}="{c.get(k)}"' for k in ("allow", "disallow") if c.get(k))
            lines[f].append(f'    <connection from="{f}" to="{t}" fromLane="{c.get("fromLane")}" '
                            f'toLane="{c.get("toLane")}"{classes}/>')
    return dict(lines)
