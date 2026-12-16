"""
File: generation/roadrunner/grades.py

Purpose:
- Heights RoadRunner's OpenDRIVE export gives steeper than a road can be, redrawn (step 4 of the build). A few
  of its elevation records carry wild coefficients, nearly all where one road runs straight on into the next:
  in College Park road 1339 starts at 9.7 m, rises to 89 m and is back at 6.5 m 37 m on, while the roads on
  either side keep a steady -2.75 %. SUMO's lanes take these heights as they are, and RoadRunner's own surface
  does not follow them (3.1 m off where SUMO's cars were replayed, development checks rr_final_replay_2611021).

    smooth_grades(xodr_in, xodr_out, limit=GRADE_LIMIT) -> counts

The rule, one for every area:
- an elevation record is too steep when its grade passes the limit anywhere on it (30 %; streets are rarely
  steeper than 20 %);
- a run of such records, followed across a road's end into the road it runs straight on into (a road link
  between two roads outside junctions), is redrawn as one cubic from the record before it to the record after
  it, with their heights and grades there;
- a junction, and either end of a junction path, is a fixed end: the junction's other paths meet the road
  there, so it keeps its height, and the cubic leaves it at the straight grade;
- a run too short for the cubic to come under the limit - a change of level squeezed into a few metres, mostly
  where RoadRunner raises a bridge by its OSM layer next to a junction - takes in the next record on each side
  that is not a fixed end, again and again, until it does (since 2026-11-04): the change is spread over the
  rest of its road or junction path and on along roads joined straight on (College Park: 4 such steps in
  junction paths, all spread; Arlington: 31 of 35);
- what still does not come under the limit between two fixed ends - a change of level a junction path cannot
  hold however it is drawn (Arlington: 5 m within the 14 m paths of one junction) - is left as it is and
  counted.
"""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET

import numpy as np
from numpy.polynomial import Polynomial

GRADE_LIMIT = 0.30
# where the largest change of height is measured along a redrawn record, in m
STEP = 0.5


def _slope_max(coef, span: float) -> float:
    """The largest grade of a + b u + c u^2 + d u^3 on 0 <= u <= span."""
    _, b, c, d = coef
    at = [0.0, span]
    if d and 0.0 < -c / (3 * d) < span:
        at.append(-c / (3 * d))
    return max(abs(b + 2 * c * u + 3 * d * u * u) for u in at)


class _Profiles:
    """The roads' elevation records, each with its span, and which road runs straight on into which."""

    def __init__(self, root):
        self.roads = {road.get("id"): road for road in root.findall("road")}
        self.records = {}
        for rid, road in self.roads.items():
            elems = sorted(road.findall("./elevationProfile/elevation"), key=lambda e: float(e.get("s")))
            starts = [float(e.get("s")) for e in elems]
            ends = starts[1:] + [float(road.get("length"))]
            self.records[rid] = [(e, s0, s1, [float(e.get(k)) for k in "abcd"])
                                 for e, s0, s1 in zip(elems, starts, ends)]

    def inside_junction(self, rid: str) -> bool:
        return self.roads[rid].get("junction", "-1") != "-1"

    def straight_on(self, rid: str, which: str):
        """The road this one runs straight on into at its predecessor or successor end, and the contact point;
        None at a junction, a dead end, or a junction path's end."""
        link = self.roads[rid].find(f"link/{which}")
        if link is None or link.get("elementType") != "road" or link.get("contactPoint") not in ("start", "end"):
            return None
        other = link.get("elementId")
        if other not in self.roads or not self.records[other] or self.inside_junction(rid) \
                or self.inside_junction(other):
            return None
        return other, link.get("contactPoint")

    def step(self, piece, forward: bool):
        """The record after (forward) or before a piece along the run, as (road, record, orientation), or None at
        a fixed end. Orientation +1: the road's s grows along the run."""
        rid, k, o = piece
        k2 = k + (o if forward else -o)
        if 0 <= k2 < len(self.records[rid]):
            return rid, k2, o
        at_far_end = (o == 1) == forward
        nxt = self.straight_on(rid, "successor" if at_far_end else "predecessor")
        if nxt is None:
            return None
        other, contact = nxt
        k_in = 0 if contact == "start" else len(self.records[other]) - 1
        o_in = (1 if contact == "start" else -1) * (1 if forward else -1)
        return other, k_in, o_in

    def span(self, piece) -> float:
        _, s0, s1, _ = self.records[piece[0]][piece[1]]
        return s1 - s0

    def end_value(self, piece, forward_end: bool):
        """Height and grade (along the run) at a piece's end towards (forward_end) or against the run."""
        rid, k, o = piece
        _, s0, s1, (a, b, c, d) = self.records[rid][k]
        u = (s1 - s0) if (o == 1) == forward_end else 0.0
        return a + b * u + c * u * u + d * u ** 3, o * (b + 2 * c * u + 3 * d * u * u)


def smooth_grades(src: str, dst: str, limit: float = GRADE_LIMIT) -> dict:
    """Redraw the runs of elevation records steeper than limit (see the module text) from src into dst.
    Returns counts; dst is RoadRunner's file unchanged when nothing was too steep."""
    tree = ET.parse(src)
    prof = _Profiles(tree.getroot())
    steep = {(rid, k) for rid, recs in prof.records.items() for k, (_, s0, s1, coef) in enumerate(recs)
             if s1 - s0 > 1e-6 and _slope_max(coef, s1 - s0) > limit}
    taken: set = set()
    out = {"limit %": round(limit * 100), "stretches": 0, "stretches smoothed": 0, "stretches widened": 0,
           "roads smoothed": 0, "largest change m": 0.0, "level changes left": 0,
           "largest level change left m": 0.0, "its length m": 0.0}
    smoothed_roads: set = set()
    for rid, k in sorted(steep, key=lambda p: (p[0], p[1])):
        if (rid, k) in taken:
            continue
        run = [(rid, k, 1)]
        ends = {}
        for forward in (True, False):
            cur = run[-1] if forward else run[0]
            while True:
                nxt = prof.step(cur, forward)
                if nxt is not None and (nxt[0], nxt[1]) in {(p[0], p[1]) for p in run}:
                    nxt = None                          # round a loop of roads: stop there as at a fixed end
                if nxt is None or (nxt[0], nxt[1]) not in steep:
                    ends[forward] = nxt
                    break
                run = run + [nxt] if forward else [nxt] + run
                cur = nxt
        taken.update((p[0], p[1]) for p in run)
        out["stretches"] += 1

        widened = False
        while True:
            length = sum(prof.span(p) for p in run)
            # heights and grades where the run meets good records; a fixed end keeps its height
            if ends[False] is not None:
                z0, m0 = prof.end_value(ends[False], forward_end=True)
            else:
                z0, m0 = prof.end_value(run[0], forward_end=False)[0], None
            if ends[True] is not None:
                z1, m1 = prof.end_value(ends[True], forward_end=False)
            else:
                z1, m1 = prof.end_value(run[-1], forward_end=True)[0], None
            straight = (z1 - z0) / max(length, 1e-6)
            m0 = straight if m0 is None else m0
            m1 = straight if m1 is None else m1
            cubic = Polynomial([z0, m0, (3 * straight - 2 * m0 - m1) / max(length, 1e-6),
                                (m0 + m1 - 2 * straight) / max(length, 1e-6) ** 2])
            if length > 1e-6 and _slope_max(list(cubic.coef) + [0.0] * (4 - len(cubic.coef)), length) <= limit:
                break
            # Too short to bring under the limit: take in the next record on each side that is not a fixed end
            # and try again (since 2026-11-04), so a change of level squeezed into a few metres of a road or a
            # junction path is spread over the rest of it, and on along roads joined straight on; a junction
            # stays a fixed end (College Park: 4 such steps in junction paths of 12 to 16 m, 0.7 to 1.65 m).
            grown = False
            for forward in (True, False):
                nb = ends[forward]
                if nb is None or (nb[0], nb[1]) in taken:
                    continue
                run = run + [nb] if forward else [nb] + run
                taken.add((nb[0], nb[1]))
                nxt = prof.step(nb, forward)
                if nxt is not None and (nxt[0], nxt[1]) in {(p[0], p[1]) for p in run}:
                    nxt = None
                ends[forward] = nxt
                grown = widened = True
            if not grown:
                break
        if length <= 1e-6:
            continue
        if _slope_max(list(cubic.coef) + [0.0] * (4 - len(cubic.coef)), length) > limit:
            out["level changes left"] += 1
            if abs(z1 - z0) > out["largest level change left m"]:
                out["largest level change left m"] = round(abs(z1 - z0), 2)
                out["its length m"] = round(length, 1)
            continue
        out["stretches widened"] = out.get("stretches widened", 0) + widened

        t = 0.0
        for piece in run:
            prid, pk, o = piece
            elem, s0, s1, old = prof.records[prid][pk]
            span = s1 - s0
            # the cubic in the record's own u = s - s0, whichever way the road runs along the run
            new = cubic(Polynomial([t if o == 1 else t + span, o])).coef
            new = list(new) + [0.0] * (4 - len(new))
            u = np.append(np.arange(0.0, span, STEP), span)
            before = Polynomial(old)(u)
            after = Polynomial(new)(u)
            out["largest change m"] = max(out["largest change m"], round(float(np.abs(after - before).max()), 2))
            for key, value in zip("abcd", new):
                elem.set(key, f"{value:.16e}")
            prof.records[prid][pk] = (elem, s0, s1, [float(v) for v in new])  # a later run may meet it
            smoothed_roads.add(prid)
            t += span
        out["stretches smoothed"] += 1

    out["roads smoothed"] = len(smoothed_roads)
    if out["stretches smoothed"]:
        tree.write(dst, encoding="UTF-8", xml_declaration=True)
    elif dst != src:
        shutil.copyfile(src, dst)
    return out
