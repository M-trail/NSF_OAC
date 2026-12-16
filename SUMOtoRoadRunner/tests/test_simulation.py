"""Check Simulation mode (sumotoroadrunner/simulation/), the part that runs without RoadRunner.

What is pinned, and why:

- a schedule and a video window refuse what cannot run: no traffic, a video
  that ends after the traffic does, a video longer than 10 minutes;
- RoadRunner is given room for the most vehicles at once plus a tenth, in steps
  of 20 from 20, and refuses more than 400;
- the video export is asked again while RoadRunner answers "Simulate the
  scenario first" (its log is not ready yet), stops at once on any other
  error, and when the log never gets ready says it is memory, with how much
  was free;
- RoadRunner steps 0.05 s (20 video frames a second): its own 0.02 s needed
  14 GB for 62 cars over 120 s and failed on the shared PC (2026-11-10);
- the whole-network camera keeps every lane inside the frame and nearer than
  4,300 m (RoadRunner draws nothing past about 4,500 m); a network too large for
  that gets no plan rather than a cut one;
- both videos are asked for at 2560 x 1440, the largest RoadRunner exports, and
  the close view is about as wide at its junction as the circle that junction
  is chosen by (150 m), not twice as wide as before 2026-11-10;
- the networks offered are the builds with a .net.xml and an .xodr, and only
  those whose RoadRunner map (0.71 x the .xodr) stays under the 26.2 MB limit
  are marked runnable;
- our behaviour asset is the CARLA one with platform SUMO and model location
  sumo_record, strings written as an 8-byte length and the bytes;
- the server answers byte ranges, which is what lets the page jump in a video;
- the SUMO half on a tiny grid with the real randomTrips, duarouter and sumo:
  trips route, the record holds the video's window only, the lights are
  recorded, the page has one frame per 0.1 s. Skipped when SUMO is missing.

    python -m tests.test_simulation
"""
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from sumotoroadrunner.simulation import page as P
from sumotoroadrunner.simulation import record as R
from sumotoroadrunner.simulation import rr_video as V
from sumotoroadrunner.simulation import runs as RUNS
from sumotoroadrunner.simulation import schedule as S
from sumotoroadrunner.web import server as W

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


def raises(fn, error=Exception):
    try:
        fn()
    except error:
        return True
    return False


# 1. Schedule and window
s = S.Schedule()
check("the default traffic is light: 600 vehicles an hour for 15 minutes, seed 42",
      (s.vehicles_per_hour, s.minutes, s.seed) == (600, 15, 42), str(s))
check("one departure every 6 s, 150 trips", math.isclose(s.period, 6.0) and s.requested == 150,
      f"{s.period} {s.requested}")
check("no traffic is refused", raises(lambda: S.Schedule(vehicles_per_hour=0), S.ScheduleError))
check("a video longer than 10 minutes is refused", raises(lambda: S.VideoWindow(seconds=601), S.ScheduleError))
w = S.VideoWindow()
check("the default video is SUMO minute 5 to 7", (w.start_s, w.end_s) == (300.0, 420.0), f"{w}")
check("a video ending after the traffic is refused",
      raises(lambda: S.VideoWindow(start_s=840, seconds=120).check_against(s), S.ScheduleError))
check("a video ending with the traffic is fine",
      not raises(lambda: S.VideoWindow(start_s=780, seconds=120).check_against(s)))

# 2. Pool size: every pool car is in RoadRunner's log at every step, so no bigger than the traffic needs
check("light traffic (7 or 17 at once) gets 20 pool cars", V.pool_size(7) == 20 and V.pool_size(17) == 20,
      f"{V.pool_size(7)} {V.pool_size(17)}")
check("42 at once gets 60 pool cars", V.pool_size(42) == 60, str(V.pool_size(42)))
check("100 at once gets 120 (100 + a tenth, up to a step of 20)", V.pool_size(100) == 120, str(V.pool_size(100)))
check("more than 400 is refused", raises(lambda: V.pool_size(380), V.VideoError))

# 2a. The export is asked again while RoadRunner's log is not ready ("Simulate the scenario first" after its 5 s
#     wait), and only then
from sumotoroadrunner.generation.roadrunner import api as A  # noqa: E402

export_dir = Path(tempfile.mkdtemp(prefix="sumotoroadrunner_test_sim_export_"))
try:
    answers = []

    def fake_call(name, fields=None, **kwargs):
        if name == "ExportVideo":
            answers.append(name)
            if len(answers) < 3:
                raise A.RoadRunnerError("ExportVideo(...) -> exit 1: ERROR: Unable to export video. Simulate the "
                                        "scenario first to export the video.")
            Path(fields["folder_path"], fields["file_name"] + ".mp4").write_bytes(b"video")
        return "ok"

    view = {"file": "whole.mp4", "resolution": "HD", "camera": {"height": 1.0, "distance": 1.0}}
    with mock.patch.object(A, "call", fake_call), mock.patch.object(V.time, "sleep", lambda s: None):
        V._export(export_dir, view, "61")
    check("a log not ready yet is waited for: the third try exports", view.get("export tries") == 3
          and (export_dir / "whole.mp4").is_file(), str(view))

    def other_error(name, fields=None, **kwargs):
        if name == "ExportVideo":
            raise A.RoadRunnerError("ExportVideo(...) -> exit 1: ERROR: something else")
        return "ok"

    with mock.patch.object(A, "call", other_error), mock.patch.object(V.time, "sleep", lambda s: None):
        check("any other export error stops at once", raises(lambda: V._export(export_dir, dict(view), "61"),
                                                             V.VideoError))

    def never_ready(name, fields=None, **kwargs):
        if name == "ExportVideo":
            raise A.RoadRunnerError("ExportVideo(...) -> exit 1: ERROR: Unable to export video. Simulate the "
                                    "scenario first to export the video.")
        return "ok"

    message = ""
    with mock.patch.object(A, "call", never_ready), mock.patch.object(V.time, "sleep", lambda s: None), \
            mock.patch.object(V, "EXPORT_WAIT_S", -1.0):
        try:
            V._export(export_dir, dict(view), "61")
        except V.VideoError as exc:
            message = str(exc)
    check("a run never ready to film says it is memory and how much was free",
          "memory" in message and "GB are free" in message, message)
finally:
    shutil.rmtree(export_dir, ignore_errors=True)

# RoadRunner's step: a whole fraction of SUMO's 0.1 s record step, so every other frame is one of its samples, and
# coarse enough that 62 cars over 120 s do not need the 14 GB RoadRunner's own 0.02 s step did (2026-11-10).
check("RoadRunner steps 0.05 s: 20 frames a second, every other one on a SUMO sample",
      math.isclose(V.STEP_S, 0.05) and math.isclose(round(0.1 / V.STEP_S) * V.STEP_S, 0.1))

# 2b. Names in the RoadRunner project: short, so the scenario's relative path to its scene stays far below
#     Windows' 260 characters (with the long build prefix it was 291, and RoadRunner could not open it)
long_prefix = "Riverdale_Park_Maryland_motorway_trunk_primary_secondary_tertiar_2611091435"
scene_name, scenario_name = V.project_names(long_prefix, 62)
check("the scene and scenario names are short and carry the build time",
      scene_name.startswith("sim_2611091435_") and scenario_name == scene_name + "_62" and len(scenario_name) < 30,
      f"{scene_name} {scenario_name}")
check("the same build always gets the same names", V.project_names(long_prefix, 62) == (scene_name, scenario_name))
check("two areas built in the same minute get different names",
      V.project_names("Hyattsville_Maryland_motorway_2611091435", 62)[0] != scene_name)
check("the scenario's path to its scene in the project is short",
      len(f"../Scenes/{scene_name}.rrscene") < 60)

# 3. The whole-network camera
def grid_lanes(width, height, step):
    lanes = []
    for x in range(0, int(width) + 1, int(step)):
        lanes.append({"p": [x, 0, x, height], "w": 3.2, "i": False})
    for y in range(0, int(height) + 1, int(step)):
        lanes.append({"p": [0, y, width, y], "w": 3.2, "i": False})
    return lanes


lanes = grid_lanes(3600, 2900, 300)
plan = V.plan_whole(lanes)
check("a 3.6 x 2.9 km network gets a whole view", plan is not None, str(plan))
if plan:
    corners = [(0, 0, 0.0), (3600, 0, 0.0), (0, 2900, 0.0), (3600, 2900, 0.0)]
    th, psi = math.radians(plan["angle deg"]), math.radians(plan["planned heading deg"])
    G = (plan["look at"][0], plan["look at"][1], 0.0)
    check("every corner is inside the frame", V._in_frame(corners, G, th, psi, plan["range m"] * 1.0001), str(plan))
    check("and nearer than 4,300 m", V._max_depth(corners, G, th, psi, plan["range m"]) < V.FAR_SAFE_M, str(plan))
    check("as slanting as fits: 50 deg or steeper", plan["angle deg"] >= 50, str(plan))
    check("height and distance are the range split by the angle",
          math.isclose(plan["height"], plan["range m"] * math.sin(th), abs_tol=0.2)
          and math.isclose(plan["distance"], plan["range m"] * math.cos(th), abs_tol=0.2), str(plan))
check("a 12 km network gets no plan rather than a cut one", V.plan_whole(grid_lanes(12000, 12000, 1000)) is None)

# The close-up camera: half the picture's width at the junction it looks at
half_width = (math.hypot(V.CLOSE_HEIGHT_M, V.CLOSE_DISTANCE_M) * math.tan(math.radians(V.VFOV_DEG / 2)) * V.ASPECT)
check("the close view is as wide at its junction as the circle the junction is chosen by, and not much wider",
      V.BUSY_RADIUS_M <= half_width <= 1.25 * V.BUSY_RADIUS_M, f"{half_width:.0f} m to each side")
check("the videos are 2560 x 1440, the largest RoadRunner exports", V.RESOLUTION == "QUADHD")

# 4. Networks offered
out = tempfile.mkdtemp(prefix="sumotoroadrunner_test_sim_out_")
try:
    def fake(prefix, xodr_bytes):
        Path(out, prefix + ".net.xml").write_text("<net/>", encoding="utf-8")
        with open(os.path.join(out, prefix + ".xodr"), "wb") as handle:
            handle.seek(xodr_bytes - 1)
            handle.write(b"\0")

    fake("Small_Town_2611090000", 20_000_000)
    fake("Big_City_2611090100", 40_000_000)
    Path(out, "No_Xodr_2611090200.net.xml").write_text("<net/>", encoding="utf-8")
    with mock.patch.object(RUNS, "get_default_out_dir", lambda: out):
        rows = {row["prefix"]: row for row in RUNS.networks()}
    check("a build without an .xodr is not offered", "No_Xodr_2611090200" not in rows, str(list(rows)))
    check("a 20 MB .xodr fits RoadRunner (map about 14.2 MB)", rows.get("Small_Town_2611090000", {}).get("fits_roadrunner"),
          str(rows.get("Small_Town_2611090000")))
    check("a 40 MB .xodr does not (map about 28.4 MB)", rows.get("Big_City_2611090100", {}).get("fits_roadrunner") is False,
          str(rows.get("Big_City_2611090100")))
    check("the build time is read from the name", rows.get("Small_Town_2611090000", {}).get("built") == "2026-11-09 00:00")
finally:
    shutil.rmtree(out, ignore_errors=True)

# 5. Our behaviour asset
from sumotoroadrunner.generation.roadrunner import api as A  # noqa: E402

real = A.project_dir() / "Assets" / "Behaviors" / "CARLA.rrbehavior.rrmeta"
if real.is_file():
    project = Path(tempfile.mkdtemp(prefix="sumotoroadrunner_test_sim_rr_"))
    try:
        (project / "Assets" / "Behaviors").mkdir(parents=True)
        shutil.copy(real, project / "Assets" / "Behaviors" / real.name)
        with mock.patch.object(A, "project_dir", lambda: project):
            first, second = V.ensure_behaviour(), V.ensure_behaviour()
        made = (project / "Assets" / "Behaviors" / "SUMO_twin.rrbehavior.rrmeta").read_bytes()
        check("the asset is made once", (first, second) == ("made", "there"), f"{first} {second}")
        check("platform SUMO and model location sumo_record, each an 8-byte length and the bytes",
              (4).to_bytes(8, "little") + b"SUMO" + (11).to_bytes(8, "little") + b"sumo_record" in made)
        check("no CARLA left in it", b"CARLA" not in made)
        check("its ids are new", not set(__import__("re").findall(rb"\{[0-9a-f-]{36}\}", made))
              & set(__import__("re").findall(rb"\{[0-9a-f-]{36}\}", real.read_bytes())))
    finally:
        shutil.rmtree(project, ignore_errors=True)
else:
    print("  (skipped: no RoadRunner project with the CARLA behaviour asset)")

# 6. Byte ranges
check("a seek asks from a byte to the end", W.parse_range("bytes=1000-", 5000) == (1000, 4999))
check("a closed range is kept", W.parse_range("bytes=10-19", 5000) == (10, 19))
check("the last N bytes", W.parse_range("bytes=-100", 5000) == (4900, 4999))
check("a range past the end is refused", W.parse_range("bytes=6000-", 5000) is None)
check("several ranges at once are not served as one", W.parse_range("bytes=0-1,5-9", 5000) is None)

# 7. The SUMO half on a tiny grid, with the real tools
try:
    home = S.sumo_home()
except FileNotFoundError:
    home = ""
netgenerate = os.path.join(home, "bin", "netgenerate.exe") if home else ""
if home and os.path.isfile(netgenerate):
    work = tempfile.mkdtemp(prefix="sumotoroadrunner_test_sim_")
    try:
        net = os.path.join(work, "grid.net.xml")
        subprocess.run([netgenerate, "--grid", "--grid.number", "4", "--grid.length", "250",
                        "--default.lanenumber", "2", "--tls.guess", "true", "-o", net],
                       capture_output=True, text=True, check=True)
        folder = os.path.join(work, "run")
        os.makedirs(folder)
        sched = S.Schedule(vehicles_per_hour=1200, minutes=4, seed=7)
        win = S.VideoWindow(start_s=60, seconds=30)
        demand = S.make_demand(net, folder, sched)
        check("random trips route on the grid", demand["routed"] > 0 and demand["requested"] == 80, str(demand))
        check("duarouter's alternatives are not left behind",
              not os.path.exists(os.path.join(folder, "routes.rou.alt.xml")))
        sumo = S.run_sumo(net, folder, sched, win)
        check("SUMO records vehicles in the window", sumo["fcd rows"] > 0 and sumo["most at once"] > 0, str(sumo))
        check("the grid's lights are recorded", sumo["lights"] > 0
              and os.path.getsize(os.path.join(folder, "tls_switch_states.xml")) > 0, str(sumo))
        check("simulation.sumocfg runs the whole schedule",
              'end value="240"' in Path(folder, "simulation.sumocfg").read_text(encoding="utf-8"))
        rec = R.Record(net, os.path.join(folder, "fcd.xml"), os.path.join(folder, "tls_switch_states.xml"))
        check("the record starts at the video's start", math.isclose(rec.t0, 60.0, abs_tol=0.11), f"{rec.t0}")
        check("and ends at its end", rec.t1 <= 90.0 + 1e-6, f"{rec.t1}")
        moving = rec.cars_at(75.05)
        check("between samples a vehicle is placed between them", len(moving) > 0, str(len(moving)))
        check("one light code per controlled lane", len(rec.lights_at(75.0)) == len(rec.bars) > 0,
              f"{len(rec.bars)}")
        data = P.page_data(rec, win.start_s, win.seconds, {"whole": {"file": "whole.mp4"}}, "test")
        check("the page has one frame per 0.1 s of the video", len(data["frames"]) == 301, str(len(data["frames"])))
        check("vehicles keep their number from frame to frame",
              len({car for frame in data["frames"] for car, *_ in frame}) == data["vehicles"])
        views = {"whole": {"file": "whole.mp4"},
                 "close": {"file": "close.mp4", "junction": V.busiest_junction(net, rec, 60, 30)}}
        check("the busiest junction is one with traffic", views["close"]["junction"]["samples"] > 0,
              str(views["close"]["junction"]))
        planned = V.plan_views(net, rec, 60, 30)
        check("both planned views ask RoadRunner for 2560 x 1440",
              [v["resolution"] for v in planned.values()] == ["QUADHD", "QUADHD"], str(planned))
        info = P.write_page(Path(folder), rec, win.start_s, win.seconds, views, "test", V.STEP_S)
        page = Path(folder, "view.html").read_text(encoding="utf-8")
        check("the page and its data are written beside the videos",
              info["frames"] == 301 and "view_data.js" in page and Path(folder, "view_data.js").is_file(), str(info))
        check("the page says which step RoadRunner was given",
              '"rr_step":0.05' in Path(folder, "view_data.js").read_text(encoding="utf-8") and "D.rr_step" in page)
    finally:
        shutil.rmtree(work, ignore_errors=True)
else:
    print("  (skipped: SUMO with netgenerate is not installed)")

print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
