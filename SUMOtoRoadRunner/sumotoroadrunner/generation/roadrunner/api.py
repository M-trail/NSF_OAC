"""
File: generation/roadrunner/api.py

Purpose:
- RoadRunner driven from Python through CmdRoadRunnerApi.exe, the command-line
  client RoadRunner installs beside itself: one call of its gRPC API
  (roadrunner_service.proto) per run, the response printed as JSON. No MATLAB
  is needed.
- Starting RoadRunner on the SUMOtoRoadRunner project when it is not running, and
  the jobs a build gives it: a new scene, build it from an OSM file, save it,
  and export it as OpenDRIVE; and when the build has changed that file, read it
  back as the saved scene. Since 2026-11-05 a build always works in a new
  RoadRunner (fresh_start(): any RoadRunner running is closed first) and closes
  it at its end (close()).

    call("Import", {"file_path": path, "format_name": "OpenDRIVE"})
    -> CmdRoadRunnerApi "Import(file_path='C:/...' format_name='OpenDRIVE')" --serverAddress=localhost:35707

Nested fields are written as paths ("csv_trajectory_settings.spawn_time.value"). Values go in single quotes
and paths with forward slashes, so a value may not contain a quote.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import time
from pathlib import Path

PORT = 35707
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# The OSM import as the development test ran it (rr_osm_2610311/scripts/rr_from_osm.py): right-hand traffic, turn
# lanes from the OSM turn:lanes arrows, roads raised by their OSM layer, and the scene emptied first.
OSM_IMPORT_SETTINGS = {
    "open_street_map_settings.build_settings.driving_side": "DRIVING_SIDE_RIGHT",
    "open_street_map_settings.build_settings.create_turn_lanes.value": True,
    "open_street_map_settings.build_settings.elevate_roads_by_layer.value": True,
    "open_street_map_settings.build_settings.clear_scene_of_existing_data.value": True,
}
# An .xodr read where it lies (development tests rr_replay_2610281 and rr_osm_replay_2611011): by default RoadRunner
# moves the file into a projection centred on the data (turned 1.22 degrees in College Park) and redraws the roads
# as curves through their points (some more than 5 m off). Read this way, its own export came back with 99.97 % of
# the road lane points and 99.4 % of the junction path points within 5 cm (largest 27 cm). Its signals come in too
# (the build's step 10 writes SUMO's traffic lights into the file).
XODR_IMPORT_SETTINGS = {
    "open_drive_settings.projection_mode": "PROJECTION_MODE_NO_PROJECTION",
    "open_drive_settings.smooth_fit_road_geometry.tolerance.value": 0.001,
    "open_drive_settings.import_signals.value": True,
}


class RoadRunnerError(RuntimeError):
    pass


def bin_dir() -> Path:
    """The folder holding AppRoadRunner.exe and CmdRoadRunnerApi.exe: ROADRUNNER_BIN if set, else the newest
    RoadRunner under Program Files."""
    if os.environ.get("ROADRUNNER_BIN"):
        found = Path(os.environ["ROADRUNNER_BIN"])
    else:
        hits = sorted(glob.glob(r"C:\Program Files\RoadRunner\R20*\roadrunner\bin\win64\CmdRoadRunnerApi.exe"))
        found = Path(hits[-1]).parent if hits else None
    if found is None or not (found / "CmdRoadRunnerApi.exe").is_file():
        raise RoadRunnerError("RoadRunner was not found. Install it (R2026b was used), or set ROADRUNNER_BIN to "
                              "the folder holding CmdRoadRunnerApi.exe, or switch off the 'roadrunner' "
                              "characteristic to build with netconvert alone.")
    return found


def project_dir() -> Path:
    """The RoadRunner project the scenes are saved in: SUMOTOROADRUNNER_RR_PROJECT if set, else
    Documents/RoadRunner/SUMOtoRoadRunner."""
    return Path(os.environ.get("SUMOTOROADRUNNER_RR_PROJECT") or Path.home() / "Documents" / "RoadRunner" / "SUMOtoRoadRunner")


def command(name: str, fields: dict | None = None) -> str:
    parts = []
    for key, value in (fields or {}).items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        text = str(value).replace("\\", "/")
        if "'" in text:
            raise ValueError(f"{key}: a value may not contain a quote: {text}")
        parts.append(f"{key}='{text}'")
    return f"{name}({' '.join(parts)})"


def call(name: str, fields: dict | None = None, port: int = PORT, timeout: float = 3600):
    cmd = command(name, fields)
    p = subprocess.run([str(bin_dir() / "CmdRoadRunnerApi.exe"), cmd, f"--serverAddress=localhost:{port}"],
                       capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    out = (p.stdout or "").strip()
    if p.returncode:
        raise RoadRunnerError(f"{cmd} -> exit {p.returncode}: {out} {(p.stderr or '').strip()}")
    return json.loads(out) if out.startswith("{") else out


def is_up(port: int = PORT) -> bool:
    """RoadRunner answers on the port and is not shutting down. One told to exit keeps answering for minutes,
    with an empty version, and does nothing it is asked (2026-11-02: a build's import and export came back at
    once and no .xodr was written)."""
    try:
        info = call("GetApplicationInfo", port=port, timeout=20)
        return bool(info.get("version")) if isinstance(info, dict) else bool(info)
    except (RoadRunnerError, subprocess.TimeoutExpired):
        return False


def running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq AppRoadRunner.exe", "/NH"], capture_output=True,
                         text=True, creationflags=NO_WINDOW).stdout
    return "AppRoadRunner.exe" in out


def start(port: int = PORT, wait: float = 600) -> bool:
    """RoadRunner with its API on the port, started on the project unless it already answers. A RoadRunner
    that runs but does not answer (busy, or opened without its API) is waited for, not doubled: a second one
    cannot open the same port. Returns True when this call started it."""
    if is_up(port):
        return False
    if running():
        t0 = time.time()
        while time.time() - t0 < wait:
            if is_up(port):
                return False
            if not running():
                break                  # it was closing; a new one is started below
            time.sleep(10)
        else:
            raise RoadRunnerError(f"RoadRunner is open but its API does not answer on port {port}. Close it and "
                                  "build again; the build starts it with the API.")
    project = project_dir()
    if not project.is_dir():
        raise RoadRunnerError(f"RoadRunner project {project} does not exist. Create it once in RoadRunner "
                              "(New Project), or set SUMOTOROADRUNNER_RR_PROJECT to an existing project.")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([str(bin_dir() / "AppRoadRunner.exe"), "--projectPath", str(project), "--apiPort", str(port)],
                     creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(5)
        if is_up(port):
            return True
    # Measured 2026-10-31: RoadRunner cannot start while the Windows session is disconnected (its log says
    # "QWindowsEGLContext: Failed to create context"); it starts once someone is logged in, e.g. over RDP.
    raise RoadRunnerError(f"RoadRunner did not answer on port {port} within {wait:.0f} s. It cannot start "
                          "while nobody is logged in to Windows (a disconnected remote session counts).")


def close(port: int = PORT, wait: float = 180) -> bool:
    """RoadRunner on the port told to exit, and waited for until it no longer answers, so the next build starts
    one of its own (since 2026-11-05: a build closes the RoadRunner it started). A College Park build's
    RoadRunner held 8 to 11 GB until closed; Exit took 13 s. Returns True when one was told to exit; nothing
    fails here, so closing never hides why a build stopped."""
    if not is_up(port):
        return False
    try:
        call("Exit", port=port, timeout=120)
    except (RoadRunnerError, subprocess.TimeoutExpired):
        pass                            # it may stop answering while it closes
    t0 = time.time()
    while time.time() - t0 < wait and is_up(port):
        time.sleep(5)
    return True


# how long a RoadRunner told to exit is given to go before it is ended
EXIT_WAIT = 120.0


def fresh_start(port: int = PORT, wait: float = 600) -> dict:
    """A new RoadRunner for every build (since 2026-11-05). Every RoadRunner running is closed first: the one answering on
    the port is told to exit and given EXIT_WAIT to go, and whatever still runs then (one opened without its API,
    one too busy to answer, one that would not exit) is ended. A RoadRunner left open for hours had slowed down
    (19 min for a 39 s import) and cut a replay's export short (development checks rr_final_replay_2611021,
    rr_replay_2611042126); a new one has neither. What those RoadRunners had open and not saved is lost. Then a
    new one is started on the project. Returns what was closed."""
    out = {"told to exit": False, "ended": False}
    if running():
        if is_up(port):
            try:
                call("Exit", port=port, timeout=120)
            except (RoadRunnerError, subprocess.TimeoutExpired):
                pass                        # it may stop answering while it closes
            out["told to exit"] = True
            t0 = time.time()
            while time.time() - t0 < EXIT_WAIT and running():
                time.sleep(3)
        if running():
            subprocess.run(["taskkill", "/IM", "AppRoadRunner.exe", "/F"], capture_output=True, text=True,
                           creationflags=NO_WINDOW)
            out["ended"] = True
            t0 = time.time()
            while time.time() - t0 < 60 and running():
                time.sleep(2)
    if not start(port, wait):
        raise RoadRunnerError(f"a RoadRunner still answered on port {port} after every one was closed")
    return out


def new_scene() -> None:
    """A new, empty scene, which a build starts from. An OSM import goes into the open scene and keeps that
    scene's projection: College Park built after Arlington in one RoadRunner session took Arlington's centre and
    lay 8 to 17 km from 0 (development test rr_final_replay_2611021). A new scene has no projection to keep, so the
    import sets its own (since 2026-11-03; development check rr_grade_check_2611031: a College Park piece imported
    after an Arlington piece took Arlington's centre and lay up to 16 km from 0, after a new scene its own
    centre, within 0.3 km)."""
    call("NewScene")


def scene_from_osm(osm_path: str, scene_name: str, xodr_path: str) -> dict:
    """RoadRunner builds a scene from the OSM file, saves it in the project as scene_name, and exports it as
    OpenDRIVE (with its geoReference: the projection RoadRunner centred on the data). Returns the seconds
    each part took."""
    took = {}
    t0 = time.time()
    call("Import", {"file_path": os.path.abspath(osm_path), "format_name": "OpenStreetMap", **OSM_IMPORT_SETTINGS})
    took["import"] = round(time.time() - t0, 1)
    t0 = time.time()
    call("SaveScene", {"file_path": scene_name})
    took["save"] = round(time.time() - t0, 1)
    t0 = time.time()
    if os.path.isfile(xodr_path):
        # RoadRunner writes over a file without cutting it to length: a second build shorter than the first kept
        # the first one's tail after </OpenDRIVE> (2026-11-02, Arlington)
        os.remove(xodr_path)
    call("Export", {"file_path": os.path.abspath(xodr_path), "format_name": "OpenDRIVE"})
    took["export"] = round(time.time() - t0, 1)
    if not os.path.isfile(xodr_path):
        raise RoadRunnerError(f"RoadRunner exported no file at {xodr_path}")
    return took


def scene_from_xodr(xodr_path: str, scene_name: str) -> dict:
    """RoadRunner builds a scene from the OpenDRIVE file and saves it in the project as scene_name, in place of
    the one its OSM import saved: once the build has moved lanes in the file itself, that scene no longer shows
    them. Returns the seconds each part took."""
    took = {}
    t0 = time.time()
    call("NewScene")
    call("Import", {"file_path": os.path.abspath(xodr_path), "format_name": "OpenDRIVE", **XODR_IMPORT_SETTINGS})
    took["import"] = round(time.time() - t0, 1)
    # no projection on the world either, or an export of the scene would be projected again (a file without a
    # geoReference leaves the world none to clear, and RoadRunner then refuses the call)
    try:
        call("ChangeWorldSettings", {"clear_world_projection": True})
    except RoadRunnerError as error:
        if "no initial world origin" not in str(error):
            raise
    t0 = time.time()
    call("SaveScene", {"file_path": scene_name})
    took["save"] = round(time.time() - t0, 1)
    return took
