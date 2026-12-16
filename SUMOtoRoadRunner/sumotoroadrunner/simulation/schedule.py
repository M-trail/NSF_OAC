"""
File: simulation/schedule.py

Purpose:
- The traffic a built network never came with, as a schedule: so many vehicles
  an hour for so many minutes, from a seed: origins and destinations drawn at random
  and pulled towards the edge of the area (randomTrips.py --fringe-factor),
  trips under 300 m left out, every vehicle inserted on the best lane at full
  speed, routed once with duarouter (randomTrips.py --validate).
- One SUMO run of that schedule, recorded for the RoadRunner video: 0.1 s
  steps, where every vehicle is every 0.1 s from the video's start (FCD), and
  every traffic light's state changes (SaveTLSSwitchStates). The run stops at
  the video's end; simulation.sumocfg beside it runs the whole schedule in SUMO
  or SUMO GUI.

The traffic is invented, and the report says so: a network built from OSM says
where the roads are and nothing about who drives on them.

Two ways randomTrips.py goes wrong, both guarded here:
1. It copies its command line into an XML comment without escaping it, and
   "--" is illegal inside one: a path with a double dash makes a route file
   SUMO refuses. It is run from inside the run folder with bare output names,
   and a network path holding "--" is refused before anything runs.
2. It exits 0 having written that unusable file, and again having dropped every
   trip. The route file is parsed and counted before this is called a success.

Main Functions:
- Schedule, VideoWindow: what to make, checked when made.
- make_demand(): trips and routes in the run folder.
- run_sumo(): the recorded run, and simulation.sumocfg.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.sax.saxutils import quoteattr

from ..shared.paths import get_sumo_paths

# Light by default: one departure every 6 s; on Riverdale Park (Maryland, 3.6 x 2.9 km) that kept at most 46
# vehicles on the road at once, which RoadRunner replays at about three times
# real time.
DEFAULT_VEHICLES_PER_HOUR = 600
DEFAULT_MINUTES = 15
DEFAULT_SEED = 42
# The video is a window of the run: RoadRunner needs a few seconds of work per
# second of video (run plus two exports), so the whole schedule is not filmed.
DEFAULT_VIDEO_START_MIN = 5.0
DEFAULT_VIDEO_SECONDS = 120.0
MAX_VIDEO_SECONDS = 600.0
# Through traffic rather than trips
# milling about inside the area, and no vehicle that appears and arrives at once.
FRINGE_FACTOR = 5.0
MIN_DISTANCE_M = 300.0
TRIP_ATTRIBUTES = 'departLane="best" departSpeed="max"'
# The record's step: the video's 20 frames a second (rr_video.STEP_S) fall on
# these 0.1 s samples and halfway between them, close enough that a car's path
# shows no corners.
STEP_S = 0.1
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ScheduleError(ValueError):
    """Traffic could not be made or run for this network."""


@dataclass(frozen=True)
class Schedule:
    """How much invented traffic, for how long, from which seed."""
    vehicles_per_hour: int = DEFAULT_VEHICLES_PER_HOUR
    minutes: float = DEFAULT_MINUTES
    seed: int = DEFAULT_SEED

    def __post_init__(self) -> None:
        if not 1 <= self.vehicles_per_hour <= 36000:
            raise ScheduleError(f"vehicles per hour has to be 1 to 36000, got {self.vehicles_per_hour}")
        if not 1 <= self.minutes <= 600:
            raise ScheduleError(f"the traffic has to last 1 to 600 minutes, got {self.minutes}")

    @property
    def seconds(self) -> float:
        return float(self.minutes) * 60.0

    @property
    def period(self) -> float:
        """Seconds between one departure and the next: what randomTrips -p takes."""
        return 3600.0 / float(self.vehicles_per_hour)

    @property
    def requested(self) -> int:
        return int(self.seconds / self.period)

    def describe(self) -> str:
        return (f"{self.vehicles_per_hour} vehicles/hour for {self.minutes:g} min "
                f"({self.requested} trips), seed {self.seed}")


@dataclass(frozen=True)
class VideoWindow:
    """The part of the run RoadRunner films: from start_s, seconds long."""
    start_s: float = DEFAULT_VIDEO_START_MIN * 60.0
    seconds: float = DEFAULT_VIDEO_SECONDS

    def __post_init__(self) -> None:
        if self.start_s < 0:
            raise ScheduleError(f"the video cannot start before the traffic, got {self.start_s:g} s")
        if not 5 <= self.seconds <= MAX_VIDEO_SECONDS:
            raise ScheduleError(f"the video has to last 5 to {MAX_VIDEO_SECONDS:g} s, got {self.seconds:g}")

    @property
    def end_s(self) -> float:
        return self.start_s + self.seconds

    def check_against(self, schedule: Schedule) -> None:
        if self.end_s > schedule.seconds + 1e-6:
            raise ScheduleError(
                f"the video ({self.start_s / 60:g} to {self.end_s / 60:g} min) has to end by the end of the "
                f"traffic ({schedule.minutes:g} min)")


def sumo_home() -> str:
    """SUMO's own folder, from the netconvert get_sumo_paths() finds."""
    netconvert, _ = get_sumo_paths()
    return os.path.dirname(os.path.dirname(netconvert))


def _python() -> str:
    """The interpreter to run SUMO's tool scripts with. The web server runs from pythonw.exe, which has no
    console; python.exe beside it prints where the script's output can be read."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        candidate = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(candidate):
            return candidate
    return exe


def _why(output: str) -> str:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    return " / ".join(lines[-3:])[:400] if lines else "no message"


def count_vehicles(routes_path: str) -> int:
    """How many vehicles the route file holds, parsed: the failure to catch is a file that is not XML."""
    try:
        root = ET.parse(routes_path).getroot()
    except ET.ParseError as exc:
        hint = ""
        if "comment" in str(exc):
            hint = (" randomTrips.py writes its own command line into an XML comment without escaping it, and a "
                    "double dash cannot appear inside one.")
        raise ScheduleError(f"the routes randomTrips.py wrote are not readable: {exc}.{hint}") from exc
    return len(root.findall("vehicle")) + len(root.findall("trip"))


def make_demand(net_path: str, folder: str, schedule: Schedule) -> dict:
    """trips.trips.xml and routes.rou.xml in FOLDER for the schedule. Returns what was asked for, what routed,
    and how long it took. Raises ScheduleError with the reason when nothing usable came out."""
    net_path = os.path.abspath(net_path)
    if not os.path.isfile(net_path):
        raise ScheduleError(f"there is no network at {net_path}")
    if "--" in net_path:
        raise ScheduleError(f"the network's path holds '--' ({net_path}); randomTrips.py would write it into an "
                            "XML comment and the route file could not be read")
    home = sumo_home()
    random_trips = os.path.join(home, "tools", "randomTrips.py")
    if not os.path.isfile(random_trips):
        raise ScheduleError(f"SUMO's randomTrips.py is not at {random_trips}")
    quiet = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiet_tool.py")
    command = [
        _python(), quiet, random_trips,
        "-n", net_path,
        "-o", "trips.trips.xml",
        "-r", "routes.rou.xml",
        "-b", "0",
        "-e", f"{schedule.seconds:g}",
        "-p", f"{schedule.period:.6f}",
        "--fringe-factor", str(FRINGE_FACTOR),
        "--min-distance", str(MIN_DISTANCE_M),
        "--trip-attributes", TRIP_ATTRIBUTES,
        "--seed", str(schedule.seed),
        "--validate",
    ]
    started = time.perf_counter()
    result = subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW, env={**os.environ, "SUMO_HOME": home})
    took = time.perf_counter() - started
    output = "\n".join(part for part in (result.stderr, result.stdout) if part).strip()
    with open(os.path.join(folder, "randomTrips.log"), "w", encoding="utf-8") as handle:
        handle.write(output + "\n")
    routes = os.path.join(folder, "routes.rou.xml")
    if result.returncode != 0:
        raise ScheduleError(f"randomTrips.py could not make traffic: {_why(output)}")
    if not os.path.isfile(routes):
        raise ScheduleError(f"randomTrips.py reported success but wrote no route file: {_why(output)}")
    routed = count_vehicles(routes)
    if routed == 0:
        note = re.search(r"Only (\d+) out of (\d+) requested trips passed validation", output)
        raise ScheduleError("no trip in this network could be routed from end to end"
                            + (f" ({note.group(0)})" if note else "")
                            + ". A network whose roads do not join up has nowhere for a trip to go.")
    # duarouter writes its alternatives beside the routes; nothing here reads them
    alternatives = os.path.join(folder, "routes.rou.alt.xml")
    if os.path.isfile(alternatives):
        os.remove(alternatives)
    return {"requested": schedule.requested, "routed": routed, "seconds": round(took, 1),
            "trips": "trips.trips.xml", "routes": "routes.rou.xml"}


def traffic_light_ids(net_path: str) -> list[str]:
    ids = set()
    for _, element in ET.iterparse(net_path, events=("end",)):
        if element.tag == "tlLogic":
            ids.add(element.get("id"))
        if element.tag in ("edge", "junction", "connection", "tlLogic"):
            element.clear()
    return sorted(ids)


def write_sumocfg(folder: str, net_path: str, end_s: float) -> str:
    """simulation.sumocfg: the whole schedule, for SUMO or SUMO GUI. The network is named by its full path
    (it stays in output/); the routes and the light recorder by their names beside the config."""
    path = os.path.join(folder, "simulation.sumocfg")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!-- Written by SUMOtoRoadRunner's simulation mode. The traffic is invented (randomTrips.py), not measured. -->\n"
            "<configuration>\n"
            "    <input>\n"
            f"        <net-file value={quoteattr(os.path.abspath(net_path).replace(os.sep, '/'))}/>\n"
            '        <route-files value="routes.rou.xml"/>\n'
            '        <additional-files value="tls.add.xml"/>\n'
            "    </input>\n"
            "    <time>\n"
            '        <begin value="0"/>\n'
            f'        <end value="{end_s:g}"/>\n'
            f'        <step-length value="{STEP_S:g}"/>\n'
            "    </time>\n"
            "</configuration>\n")
    return path


def run_sumo(net_path: str, folder: str, schedule: Schedule, window: VideoWindow) -> dict:
    """The recorded run, from 0 to the video's end: fcd.xml (every vehicle every 0.1 s from the video's start),
    tls_switch_states.xml (every light's changes from 0), stats.xml. Returns what the record holds."""
    home = sumo_home()
    sumo = os.path.join(home, "bin", "sumo.exe")
    if not os.path.isfile(sumo):
        sumo = sumo[:-4]
    if not os.path.isfile(sumo):
        raise ScheduleError(f"SUMO is installed but sumo is not in {os.path.dirname(sumo)}")
    lights = traffic_light_ids(net_path)
    with open(os.path.join(folder, "tls.add.xml"), "w", encoding="utf-8") as handle:
        handle.write("<additional>\n" + "".join(
            f'    <timedEvent type="SaveTLSSwitchStates" source={quoteattr(t)} dest="tls_switch_states.xml"/>\n'
            for t in lights) + "</additional>\n")
    config = write_sumocfg(folder, net_path, schedule.seconds)
    command = [sumo, "-c", os.path.basename(config),
               "--end", f"{window.end_s:g}",
               "--seed", str(schedule.seed),
               # lane changes drawn over 3 s rather than as a jump, so a car crossing lanes in the video glides
               "--lanechange.duration", "3",
               "--fcd-output", "fcd.xml",
               "--device.fcd.begin", f"{window.start_s:g}",
               "--device.fcd.period", f"{STEP_S:g}",
               "--fcd-output.attributes", "x,y,z,angle,speed,slope",
               "--statistic-output", "stats.xml",
               "--log", "sumo_messages.log",
               "--no-step-log", "true"]
    started = time.perf_counter()
    result = subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW, env={**os.environ, "SUMO_HOME": home})
    took = time.perf_counter() - started
    with open(os.path.join(folder, "sumo.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(part for part in (result.stdout, result.stderr) if part) + "\n")
    if result.returncode != 0 or not os.path.isfile(os.path.join(folder, "fcd.xml")):
        raise ScheduleError(f"SUMO stopped ({result.returncode}): {_why(result.stderr or result.stdout)}")
    most, rows, seen = 0, 0, set()
    for _, element in ET.iterparse(os.path.join(folder, "fcd.xml"), events=("end",)):
        if element.tag == "timestep":
            vehicles = element.findall("vehicle")
            most, rows = max(most, len(vehicles)), rows + len(vehicles)
            seen.update(v.get("id") for v in vehicles)
            element.clear()
    out = {"lights": len(lights), "vehicles in the video": len(seen), "most at once": most, "fcd rows": rows,
           "seconds": round(took, 1)}
    try:
        stats = ET.parse(os.path.join(folder, "stats.xml")).getroot()
        teleports = stats.find("teleports")
        safety = stats.find("safety")
        out["teleports"] = int(teleports.get("total", 0)) if teleports is not None else None
        out["collisions"] = int(safety.get("collisions", 0)) if safety is not None else None
    except (ET.ParseError, OSError, ValueError):
        pass
    if rows == 0:
        raise ScheduleError(f"no vehicle was on the road in the video's window ({window.start_s / 60:g} to "
                            f"{window.end_s / 60:g} min); start it later or ask for more traffic")
    return out
