"""
File: generation/network_fixes/arrows.py

Purpose:
- Step 7 of the network fixes (fix_for_3d): lanes set from the OSM arrows
  (turn:lanes) where netconvert gave the arrows up.

Why:
- netconvert drops a road's turn:lanes when the arrows do not fit the roads it
  finds there ("Cannot apply turn sign information for edge ...") and then
  picks the lanes itself. On College Park that sent the left lanes of the exit
  ramp 21756/21757 onto the ramp 22557 instead of on along the main road.

What - for every such road whose arrows give one entry per lane:
- through (or an unmarked lane) goes to the road leaving most nearly straight
  on, within STRAIGHT_DEG; left arrows to the roads on the left of it, the one
  nearest each arrow's nominal turn (slight 45, plain 90, sharp 135 degrees);
  right arrows the same on the right; reverse to a road turning back; each
  road to one direction;
- a direction's lanes go to its road's lanes on the side of the turn (left
  turns to its leftmost lanes, right turns and straight on from the right);
  extra lanes share the last one;
- a road no arrow is matched to loses its lanes only when every lane carries
  a marked arrow (no unmarked lane, which might still turn there) and no
  arrow shows the way the car turns onto it - straight on within
  STRAIGHT_DEG, back from BACK_DEG, else left or right, from the roads' way
  over HEADING_M metres at the junction (on College Park the last half metre
  of Guilford Drive bends a U-turn round to 136 degrees). Otherwise it keeps
  the lanes netconvert gave it: the arrows cannot tell which of two roads
  the same way they mean (College Park's Beltway exit ramp turns left onto
  Baltimore Avenue and onto the on-ramp beside it; Arlington's K Street goes
  on onto the Whitehurst Freeway and onto K Street). At a joined junction
  the arrows may tell the turn as a whole (at a dual carriageway a left
  turn first crosses one carriageway straight on) or the turn at the first
  of its OSM nodes where the car could go more than one way (the tagged way
  may end before it, and the next node may be a junction of its own), so a
  road goes only when neither is shown, and stays when no OSM way inside
  the junction leads to it. On College Park Campus Drive's arrows (through,
  through, right) end 8 m before Adelphi Road, where it turns left: that
  turn goes. On Arlington the turn from South Eads Street back onto
  1365254352 is a left onto North Rotary Road and a turn at its next node:
  it stays;
- a lane of a road it goes to that nothing else feeds is fed from the nearest
  of its lanes going there (a split), so no lane is left starting from nothing;
- a lane whose arrows find no road is left for the merge rule (step 8).
- A road ending where there is only one road to go on to is left alone: its
  arrows are for the junction after that one.
- The trip check afterwards puts back any road whose change loses a trip -
  not counting a trip through a turn the road loses that way, which the OSM
  rules out.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

from .merges import ONE_WAY_TYPES, load, ways_of

STRAIGHT_DEG, SIDE_MARGIN_DEG, BACK_DEG, HEADING_M = 45.0, 5.0, 165.0, 20.0
NOMINAL = {"sharp_left": 135, "left": 90, "slight_left": 45, "through": 0, "none": 0, "merge_to_left": 0,
           "merge_to_right": 0, "slight_right": -45, "right": -90, "sharp_right": -135, "reverse": 180}
STRAIGHT = {"through", "none", "merge_to_left", "merge_to_right"}
FAMILY = {**{n: "straight" for n in STRAIGHT}, "slight_left": "left", "left": "left", "sharp_left": "left",
          "slight_right": "right", "right": "right", "sharp_right": "right", "reverse": "back"}


def _family(a: float) -> str:
    """'straight', 'left', 'right' or 'back': a turn of a degrees, left positive."""
    return "straight" if abs(a) <= STRAIGHT_DEG else "back" if abs(a) >= BACK_DEG else "left" if a > 0 else "right"


def _turn(d1, d2) -> str:
    """The turn from direction d1 onto direction d2, as _family."""
    return _family((math.degrees(math.atan2(d2[1], d2[0]) - math.atan2(d1[1], d1[0])) + 180) % 360 - 180)


def _first_turn(net, osm_path: str, joins_path: str | None):
    """A function (joined junction, road, target, approach direction, end of the road, start of the target,
    target direction) -> the turn the car makes at the first of the junction's OSM nodes on its way where it
    could go more than one way, not counting back the way it came (the node the road's arrows describe), or
    None when no OSM way inside the junction leads to the target. The way is followed from the junction's
    node on the road's own OSM way to the one on the target's, through the junction's nodes and the points
    that only shape a way."""
    import xml.etree.ElementTree as ET
    from collections import deque

    import numpy as np
    import pyproj

    if not joins_path:
        return lambda *args: None
    members = {}
    for j in ET.parse(joins_path).getroot().findall("join"):
        nodes = j.get("nodes").split()
        members["cluster_" + "_".join(nodes)] = nodes
    loc = net.find("location")
    off = [float(v) for v in loc.get("netOffset").split(",")]
    proj = pyproj.Proj(loc.get("projParameter"))
    where, succ, near, refs_of = {}, defaultdict(set), defaultdict(set), {}
    for _, el in ET.iterparse(osm_path, events=("end",)):
        if el.tag == "node":
            where[el.get("id")] = (float(el.get("lon")), float(el.get("lat")))
            el.clear()
        elif el.tag == "way":
            t = {x.get("k"): x.get("v") for x in el.findall("tag")}
            if "highway" in t:
                refs = refs_of[el.get("id")] = [nd.get("ref") for nd in el.findall("nd")]
                one = t.get("oneway") in ("yes", "true", "1") or t.get("junction") == "roundabout" \
                    or (t.get("highway") in ONE_WAY_TYPES and t.get("oneway") != "no")
                for a, b in zip(refs, refs[1:]):
                    near[a].add(b)
                    near[b].add(a)
                    if t.get("oneway") == "-1":
                        succ[b].add(a)
                    else:
                        succ[a].add(b)
                        if not one:
                            succ[b].add(a)
            el.clear()

    def xy(n):
        x, y = proj(*where[n])
        return np.array([x + off[0], y + off[1]])

    def on(edge, nodes, point):
        """(the junction's node on the edge's own OSM ways nearest the point - any of its nodes if none is,
        the node before it on the way as the edge runs)."""
        found = []
        for w in ways_of(edge):
            refs = refs_of.get(w, [])[::-1] if edge.get("id").startswith("-") else refs_of.get(w, [])
            found += [(n, refs[i - 1] if i else None) for i, n in enumerate(refs) if n in nodes]
        return min(found or [(n, None) for n in nodes], key=lambda f: np.linalg.norm(xy(f[0]) - point))

    def first_turn(junction, road, target, approach, end, start, direction):
        stem = junction[:junction.index("_#")] if "_#" in junction else junction
        nodes = members.get(junction) or next((ns for name, ns in members.items() if name.startswith(stem)), [])
        nodes = {n for n in nodes if n in where}
        if not nodes:
            return None
        (a, before), (goal, _) = on(road, nodes, end), on(target, nodes, start)
        prev, queue = {a: None}, deque([a])
        while queue and goal not in prev:
            u = queue.popleft()
            for v in succ[u]:
                if (v in nodes or len(near[v]) <= 2) and v not in prev:
                    prev[v] = u
                    queue.append(v)
        if goal not in prev:
            return None
        path = [goal]
        while prev[path[-1]] is not None:
            path.append(prev[path[-1]])
        path.reverse()
        for k, n in enumerate(path):
            if k == len(path) - 1:                          # the target leaves the first such node
                return _turn(approach, direction)
            if len(succ[n] - {path[k - 1] if k else before}) > 1:
                return _turn(approach, xy(path[k + 1]) - xy(n))
        return None
    return first_turn


def lanes_from_arrows(net_path: str, osm_path: str, log_path: str,
                      joins_path: str | None = None) -> tuple[dict[str, list[str]], list[str], set[tuple[str, str]]]:
    """({road: its connection lines}, report lines, {(road, road it no longer goes to)}) for the roads of
    net_path whose arrows netconvert gave up, as its log (written with every warning) says. Each road's
    lines are all its connections; the turns it loses are those of a road with every lane marked that no
    arrow shows - at a joined junction (its nodes from net_path's joins file) neither as a whole nor at
    its first node where the car could go more than one way."""
    import numpy as np

    net, edges, outs, tags = load(net_path, osm_path)
    lane_shape = {l.get("id"): np.array([tuple(map(float, p.split(",")[:2])) for p in l.get("shape").split()])
                  for e in edges.values() for l in e.findall("lane")}
    first_turn = _first_turn(net, osm_path, joins_path)
    fed = defaultdict(lambda: defaultdict(set))         # road -> its lane -> the roads feeding it
    for frm, cs in outs.items():
        for c in cs:
            fed[c.get("to")][int(c.get("toLane"))].add(frm)
    warned = set()
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"Warning: Cannot apply turn sign information for edge '([^']+)'", line)
            if m:
                warned.add(m.group(1))

    def lane_arrows(edge):
        """{SUMO lane index: set of OSM arrow names} from the last way with turn:lanes, or {}."""
        n = len(edge.findall("lane"))
        back = edge.get("id").startswith("-")
        for w in reversed(ways_of(edge)):
            t = tags.get(w, {})
            spec = t.get("turn:lanes:backward" if back else "turn:lanes:forward") or (None if back else t.get("turn:lanes"))
            if spec is None:
                continue
            parts = spec.split("|")
            if len(parts) != n:
                return {}
            return {n - 1 - p: {c.strip() or "none" for c in part.split(";")} for p, part in enumerate(parts)}
        return {}

    def direction(points, at_end):
        d = points[-1] - points[-2] if at_end else points[1] - points[0]
        return math.atan2(d[1], d[0])

    def heading(points, at_end):
        """The lane's way over its last (or first) HEADING_M metres, not bent by the curve into the junction."""
        pts = points[::-1] if at_end else points
        far, run = pts[-1], 0.0
        for a, b in zip(pts, pts[1:]):
            run += float(np.linalg.norm(b - a))
            if run >= HEADING_M:
                far = b
                break
        return pts[0] - far if at_end else far - pts[0]

    def turn(eid, to):
        """The real turn from eid onto to, degrees, left positive."""
        a = direction(lane_shape[f"{eid}_0"], True)
        b = direction(lane_shape[f"{to}_0"], False)
        t = math.degrees((b - a + math.pi) % (2 * math.pi) - math.pi)
        return 180.0 if eid.lstrip("-") == to.lstrip("-") and eid != to else t

    by_road, ruled_out = {}, set()
    for eid in sorted(warned):
        if eid not in edges:
            continue
        arrows = lane_arrows(edges[eid])
        if not arrows or any(n not in NOMINAL for names in arrows.values() for n in names):
            continue
        roads = sorted({c.get("to") for c in outs.get(eid, [])})
        own_back = eid[1:] if eid.startswith("-") else "-" + eid
        if len(set(roads) - {own_back}) <= 1:
            continue
        angle = {r: turn(eid, r) for r in roads}
        names = sorted({n for ns in arrows.values() for n in ns}, key=lambda n: NOMINAL[n])
        target, used = {}, set()
        # straight on first: the road nearest 0 degrees, within STRAIGHT_DEG
        through = min((r for r in roads if abs(angle[r]) <= STRAIGHT_DEG), key=lambda r: abs(angle[r]), default=None)
        if through is not None and any(n in STRAIGHT for n in names):
            for n in names:
                if n in STRAIGHT:
                    target[n] = through
            used.add(through)
        ref = angle[through] if through is not None else 0.0
        # then each side, the road nearest each arrow's nominal turn
        for side_names, on_side in (([n for n in names if 0 < NOMINAL[n] < 180], lambda a: a > ref + SIDE_MARGIN_DEG),
                                    ([n for n in names if NOMINAL[n] < 0], lambda a: a < ref - SIDE_MARGIN_DEG)):
            for n in sorted(side_names, key=lambda n: -abs(NOMINAL[n])):
                cands = [r for r in roads if r not in used and on_side(angle[r]) and abs(angle[r]) < BACK_DEG]
                if cands:
                    r = min(cands, key=lambda r: abs(angle[r] - NOMINAL[n]))
                    target[n] = r
                    used.add(r)
        if "reverse" in names:
            back = [r for r in roads if r not in used and abs(angle[r]) >= BACK_DEG]
            if back:
                target["reverse"] = back[0]
                used.add(back[0])
        lanes_to = defaultdict(set)
        for lane, ns in arrows.items():
            for n in ns:
                if n in target:
                    lanes_to[target[n]].add(lane)
        if not lanes_to:                                    # no arrow finds a road: the road is left as it is
            continue
        new = []
        for to, lanes in lanes_to.items():
            m = len(edges[to].findall("lane"))
            lanes = sorted(lanes)
            t = turn(eid, to)
            if t > 20:                                      # left: leftmost lanes to the target's leftmost
                new += [(lane, to, max(m - 1 - k, 0)) for k, lane in enumerate(reversed(lanes))]
            else:                                           # right, or straight on: from the right
                new += [(lane, to, min(k, m - 1)) for k, lane in enumerate(lanes)]
            # a lane of `to` nothing else feeds: split the nearest of ours going there
            mine = [(fl, tl) for fl, t, tl in new if t == to]
            for tl in range(m):
                if any(t == to and x == tl for _, t, x in new) or (fed[to][tl] - {eid}):
                    continue
                fl = min(mine, key=lambda p: abs(p[1] - tl))[0]
                new.append((fl, to, tl))
        old = {(int(c.get("fromLane")), c.get("to"), int(c.get("toLane"))) for c in outs.get(eid, [])}
        dropped = sorted(set(roads) - set(lanes_to))
        marked = all(not (ns & {"none"}) for ns in arrows.values())
        # a road the car turns onto in a way no arrow shows goes; the others keep the lanes netconvert gave
        # them. At a joined junction the arrows may tell the turn as a whole or the turn at its first node
        # with more than one way on: a road goes only when neither is shown (and stays when no OSM way
        # inside the junction leads there)
        shown = {FAMILY[n] for ns in arrows.values() for n in ns}
        junction, here = edges[eid].get("to"), lane_shape[f"{eid}_0"]
        told = []
        for to in dropped if marked else []:
            there = lane_shape[f"{to}_0"]
            whole = _turn(heading(here, True), heading(there, False))
            first = first_turn(junction, edges[eid], edges[to], heading(here, True), here[-1], there[0],
                               heading(there, False)) if junction.startswith("cluster_") else whole
            if whole not in shown and first is not None and first not in shown:
                told.append(to)
        new += [c for c in old if c[1] in dropped and c[1] not in told]    # an unmarked lane may still turn there
        if not new or set(new) == old:
            continue
        by_road[eid] = [f'    <connection from="{eid}" to="{to}" fromLane="{lane}" toLane="{tl}"/>'
                        for lane, to, tl in sorted(new)]
        ruled_out |= {(eid, to) for to in told}
    return by_road, [f"  Roads whose OSM arrows netconvert gave up: {len(warned)}; set from their arrows: {len(by_road)}"], \
        ruled_out
