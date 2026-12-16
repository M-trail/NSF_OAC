"""
File: simulation/record.py

Purpose:
- One SUMO run, read back for the two things that play it: RoadRunner, which is
  given every vehicle's place at every step of its own run, and the side-by-side
  page, which draws the network, the vehicles and the traffic lights.

What it reads:
- the network's lanes (all of them, junction paths too) and, for each lane a
  light controls, a bar across its end coloured by that light's links;
- fcd.xml: each vehicle's front bumper every 0.1 s. A vehicle is placed at its
  middle, half a car length back along its heading and slope (SUMO's default
  car is 5 m), which is where RoadRunner puts a vehicle's origin;
- tls_switch_states.xml: every light's state from each switch on.

Main Functions:
- Record(net, fcd, tls).cars_at(t): every vehicle on the road at t, linear
  between the 0.1 s samples (heading the short way round).
- Record.lights_at(t): one colour code per bar.
"""

from __future__ import annotations

import bisect
import math
import xml.etree.ElementTree as ET

LENGTH_M = 5.0                     # randomTrips gives no vType: SUMO's default passenger car
COLOUR_RANK = {"G": 3, "g": 3, "y": 2, "Y": 2, "u": 2, "r": 1, "R": 1, "s": 1, "o": 0, "O": 0}


def wrap(angle: float) -> float:
    angle = math.fmod(angle + math.pi, 2 * math.pi)
    if angle <= 0:
        angle += 2 * math.pi
    return angle - math.pi


class Record:
    def __init__(self, net_path: str, fcd_path: str, tls_path: str | None = None) -> None:
        net = ET.parse(net_path).getroot()
        self.lanes, shape_of = [], {}
        for edge in net.iter("edge"):
            internal = edge.get("function") == "internal"
            for lane in edge.iter("lane"):
                points = [tuple(float(v) for v in p.split(",")[:2]) for p in lane.get("shape").split()]
                width = float(lane.get("width", 3.2))
                shape_of[lane.get("id")] = (points, width)
                self.lanes.append({"p": [round(c, 2) for xy in points for c in xy], "w": width, "i": internal})
        xs = [x for lane in self.lanes for x in lane["p"][0::2]]
        ys = [y for lane in self.lanes for y in lane["p"][1::2]]
        self.bounds = [min(xs), min(ys), max(xs), max(ys)]
        links: dict[tuple[str, str], list[int]] = {}
        for connection in net.iter("connection"):
            if connection.get("tl"):
                key = (connection.get("tl"), f"{connection.get('from')}_{connection.get('fromLane')}")
                links.setdefault(key, []).append(int(connection.get("linkIndex")))
        self.bars = []
        for (light, lane), indices in sorted(links.items()):
            if lane not in shape_of:
                continue
            points, width = shape_of[lane]
            (x1, y1), (x2, y2) = points[-2], points[-1]
            heading = math.atan2(y2 - y1, x2 - x1)
            nx, ny = -math.sin(heading) * width / 2, math.cos(heading) * width / 2
            self.bars.append({"tl": light, "idx": indices,
                              "p": [round(v, 2) for v in (x2 + nx, y2 + ny, x2 - nx, y2 - ny)]})
        self.tls: dict[str, list[tuple[float, str]]] = {}
        if tls_path:
            for element in ET.parse(tls_path).getroot():
                if element.get("state") is not None:
                    self.tls.setdefault(element.get("id"), []).append((float(element.get("time")),
                                                                       element.get("state")))
        for states in self.tls.values():
            states.sort()
        self.tls_times = {key: [t for t, _ in states] for key, states in self.tls.items()}

        cars: dict[str, list[tuple]] = {}
        most = 0
        for _, element in ET.iterparse(fcd_path, events=("end",)):
            if element.tag != "timestep":
                continue
            t = float(element.get("time"))
            vehicles = element.findall("vehicle")
            most = max(most, len(vehicles))
            for vehicle in vehicles:
                yaw = wrap(math.radians(90.0 - float(vehicle.get("angle"))))
                slope = math.radians(float(vehicle.get("slope", 0.0)))
                x, y, z = float(vehicle.get("x")), float(vehicle.get("y")), float(vehicle.get("z", 0.0))
                back = LENGTH_M / 2
                cars.setdefault(vehicle.get("id"), []).append(
                    (t, x - back * math.cos(slope) * math.cos(yaw), y - back * math.cos(slope) * math.sin(yaw),
                     z - back * math.sin(slope), yaw, slope, float(vehicle.get("speed"))))
            element.clear()
        if not cars:
            raise ValueError(f"{fcd_path} holds no vehicle")
        self.cars = cars
        self.most_at_once = most
        self.times = {car: [row[0] for row in rows] for car, rows in cars.items()}
        self.span = {car: (rows[0][0], rows[-1][0]) for car, rows in cars.items()}
        self.t0 = min(a for a, _ in self.span.values())
        self.t1 = max(b for _, b in self.span.values())

    def cars_at(self, t: float) -> dict[str, tuple]:
        """{car: (x, y, z, yaw, pitch, speed)} of the vehicles on the road at t, linear between samples."""
        out = {}
        for car, (a, b) in self.span.items():
            if not a <= t <= b + 1e-9:
                continue
            rows, times = self.cars[car], self.times[car]
            i = bisect.bisect_right(times, t + 1e-9) - 1
            if i < 0:
                continue
            p = rows[i]
            if i + 1 < len(rows):
                q = rows[i + 1]
                f = (t - p[0]) / (q[0] - p[0]) if q[0] > p[0] else 0.0
                out[car] = (p[1] + f * (q[1] - p[1]), p[2] + f * (q[2] - p[2]), p[3] + f * (q[3] - p[3]),
                            p[4] + f * wrap(q[4] - p[4]), p[5] + f * (q[5] - p[5]), p[6] + f * (q[6] - p[6]))
            elif t - p[0] < 0.05:
                out[car] = p[1:]
        return out

    def lights_at(self, t: float) -> list[str]:
        """One code per bar: G, Y or R by the most permissive of its links, O for a light with no record."""
        codes = []
        for bar in self.bars:
            states, times = self.tls.get(bar["tl"]), self.tls_times.get(bar["tl"])
            if not states:
                codes.append("O")
                continue
            i = max(bisect.bisect_right(times, t + 1e-9) - 1, 0)
            state = states[i][1]
            chars = [state[k] for k in bar["idx"] if k < len(state)]
            best = max(chars, key=lambda c: COLOUR_RANK.get(c, 0)) if chars else "o"
            codes.append({3: "G", 2: "Y", 1: "R", 0: "O"}[COLOUR_RANK.get(best, 0)])
        return codes
