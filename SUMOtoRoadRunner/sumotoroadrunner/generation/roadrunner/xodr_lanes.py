"""
File: generation/roadrunner/xodr_lanes.py

Purpose:
- OpenDRIVE lanes as sampled centre lines: points (x, y, z), the direction of
  travel and the width. Written for the development checks
  (rr_replay_2610281) and brought here as it is.

    lanes = read_lanes(path, step=0.5, types=("driving", "restricted"))
    -> list of Lane(road, junction, section, lane_id, type, xy (n,2), z (n,), heading (n,), width (n,))

Reference lines: line, arc, spiral (clothoid, integrated numerically in steps of at most 0.05 m), poly3 and
paramPoly3 (normalized or arcLength). Lanes: laneOffset, laneSections, width records (border records
are not handled: a file with them stops). Heights: elevationProfile at the reference line (superelevation
and lane heights are not applied). Direction of travel: RoadRunner's travelDir (userData vectorLane) when a
lane has one, else right lanes (negative ids) along the reference line, left lanes against it (right-hand
traffic).
"""
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import numpy as np

SPIRAL_DS = 0.05


@dataclass
class Lane:
    road: str
    junction: str
    section: int
    lane_id: int
    type: str
    xy: np.ndarray
    z: np.ndarray
    heading: np.ndarray
    width: np.ndarray


def cubic(records, s):
    """Piecewise cubic (start, a, b, c, d) at every s."""
    if not records:
        return np.zeros_like(s)
    records = sorted(records)
    starts = np.array([r[0] for r in records])
    coef = np.array([r[1:] for r in records])
    i = np.clip(np.searchsorted(starts, s, side="right") - 1, 0, len(records) - 1)
    u = s - starts[i]
    a, b, c, d = coef[i].T
    return a + b * u + c * u * u + d * u ** 3


def spiral(x0, y0, h0, k0, k1, length, ds):
    """Points of a clothoid at distances ds (0..length) from its start."""
    n = max(2, int(math.ceil(length / SPIRAL_DS)) + 1)
    s = np.linspace(0.0, length, n)
    dk = (k1 - k0) / length if length > 0 else 0.0
    th = h0 + k0 * s + 0.5 * dk * s * s
    c, si = np.cos(th), np.sin(th)
    step = np.diff(s)
    x = x0 + np.concatenate([[0.0], np.cumsum(0.5 * (c[1:] + c[:-1]) * step)])
    y = y0 + np.concatenate([[0.0], np.cumsum(0.5 * (si[1:] + si[:-1]) * step)])
    return np.interp(ds, s, x), np.interp(ds, s, y), h0 + k0 * ds + 0.5 * dk * ds * ds


def reference(road, s):
    geoms = road.findall("./planView/geometry")
    starts = np.array([float(g.get("s")) for g in geoms])
    which = np.clip(np.searchsorted(starts, s, side="right") - 1, 0, len(geoms) - 1)
    x, y, h = (np.empty_like(s) for _ in range(3))
    for k, g in enumerate(geoms):
        m = which == k
        if not m.any():
            continue
        x0, y0, h0, length = (float(g.get(a)) for a in ("x", "y", "hdg", "length"))
        ds = np.clip(s[m] - starts[k], 0.0, length)
        kind = g[0]
        if kind.tag == "line":
            x[m], y[m], h[m] = x0 + ds * math.cos(h0), y0 + ds * math.sin(h0), h0
        elif kind.tag == "arc":
            kappa = float(kind.get("curvature"))
            if abs(kappa) < 1e-12:
                x[m], y[m], h[m] = x0 + ds * math.cos(h0), y0 + ds * math.sin(h0), h0
            else:
                x[m] = x0 + (np.sin(h0 + kappa * ds) - math.sin(h0)) / kappa
                y[m] = y0 + (math.cos(h0) - np.cos(h0 + kappa * ds)) / kappa
                h[m] = h0 + kappa * ds
        elif kind.tag == "spiral":
            x[m], y[m], h[m] = spiral(x0, y0, h0, float(kind.get("curvStart")), float(kind.get("curvEnd")), length, ds)
        elif kind.tag in ("poly3", "paramPoly3"):
            if kind.tag == "poly3":
                # v = a + b u + c u^2 + d u^3 along u; sample u by arc length numerically
                a, b, c, d = (float(kind.get(q)) for q in "abcd")
                uu = np.linspace(0.0, length * 1.5, max(50, int(length / SPIRAL_DS)))
                vv = a + b * uu + c * uu ** 2 + d * uu ** 3
                arc = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(uu), np.diff(vv)))])
                u = np.interp(ds, arc, uu)
                v = a + b * u + c * u ** 2 + d * u ** 3
                du, dv = np.ones_like(u), b + 2 * c * u + 3 * d * u ** 2
            else:
                cf = {q: float(kind.get(q)) for q in ("aU", "bU", "cU", "dU", "aV", "bV", "cV", "dV")}
                p = ds / length if kind.get("pRange", "normalized") == "normalized" else ds
                u = cf["aU"] + cf["bU"] * p + cf["cU"] * p * p + cf["dU"] * p ** 3
                v = cf["aV"] + cf["bV"] * p + cf["cV"] * p * p + cf["dV"] * p ** 3
                du = cf["bU"] + 2 * cf["cU"] * p + 3 * cf["dU"] * p * p
                dv = cf["bV"] + 2 * cf["cV"] * p + 3 * cf["dV"] * p * p
            x[m] = x0 + u * math.cos(h0) - v * math.sin(h0)
            y[m] = y0 + u * math.sin(h0) + v * math.cos(h0)
            h[m] = h0 + np.arctan2(dv, du)
        else:
            raise ValueError(f"road {road.get('id')}: geometry {kind.tag} is not handled")
    return x, y, h


def records(elements, keys):
    return [tuple(float(e.get(k)) for k in keys) for e in elements]


def road_lanes(road, step, types):
    length = float(road.get("length"))
    s = np.append(np.arange(0.0, length, step), length)
    x, y, h = reference(road, s)
    nx, ny = -np.sin(h), np.cos(h)
    offset = cubic(records(road.findall("./lanes/laneOffset"), "sabcd"), s)
    elev = road.findall("./elevationProfile/elevation")
    z = cubic(records(elev, "sabcd"), s)
    sections = road.findall("./lanes/laneSection")
    starts = np.array([float(sec.get("s")) for sec in sections])
    which = np.clip(np.searchsorted(starts, s, side="right") - 1, 0, len(sections) - 1)
    out = []
    for k, sec in enumerate(sections):
        m = np.flatnonzero(which == k)
        # a section's last sample is also its successor's first: keep the shared s on both sides
        if k + 1 < len(sections) and len(m):
            nxt = np.flatnonzero(np.isclose(s, starts[k + 1]))
            m = np.union1d(m, nxt)
        if len(m) < 2:
            continue
        for side, sign in (("right", -1), ("left", 1)):
            lanes = sec.findall(f"./{side}/lane")
            lanes = sorted(lanes, key=lambda ln: abs(int(ln.get("id"))))
            t = offset[m].copy()
            for lane in lanes:
                if lane.find("border") is not None and lane.find("width") is None:
                    raise ValueError(f"road {road.get('id')} lane {lane.get('id')}: border records are not handled")
                w = cubic([(starts[k] + r[0],) + r[1:] for r in records(lane.findall("width"), ("sOffset", "a", "b", "c", "d"))],
                          s[m])
                centre = t + sign * w / 2
                t = t + sign * w
                if lane.get("type") not in types:
                    continue
                xy = np.column_stack([x[m] + centre * nx[m], y[m] + centre * ny[m]])
                # RoadRunner's own direction of travel when it gives one: re-importing its export, it writes
                # some junction paths as right lanes driven backward (from the road's end to its start)
                vector = lane.find("./userData/vectorLane")
                travel = vector.get("travelDir") if vector is not None else None
                forward = travel == "forward" if travel in ("forward", "backward") else sign < 0
                heading = h[m] if forward else h[m] + math.pi
                out.append(Lane(road.get("id"), road.get("junction"), k, int(lane.get("id")), lane.get("type"),
                                xy, z[m].copy(), np.mod(heading + math.pi, 2 * math.pi) - math.pi, w))
    return out


def read_lanes(path, step=0.5, types=("driving", "restricted")):
    root = ET.parse(path).getroot()
    lanes = []
    for road in root.findall("road"):
        lanes.extend(road_lanes(road, step, set(types)))
    return lanes
