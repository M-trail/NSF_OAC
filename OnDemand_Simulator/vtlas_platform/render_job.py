#!/usr/bin/env python3
"""Render one on-demand scenario. Run by worker.py under the carla venv.

    python render_job.py <job.json>

job.json: {"params": {...normalized...}, "out_dir": "/abs/tmp/dir"}

Progress and the result are printed on stdout as lines starting with
``@@VTLAS `` followed by JSON; everything else on stdout/stderr (SUMO, CARLA,
tqdm, logging) is just log output.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
import params as P  # noqa: E402

sys.path.insert(0, str(config.GENERATOR_DIR))
import generate_videos as gv  # noqa: E402  (imports carla, needs SUMO_HOME)
import carla  # noqa: E402


def emit(**event) -> None:
    sys.stdout.write("@@VTLAS " + json.dumps(event) + "\n")
    sys.stdout.flush()


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    job = json.loads(Path(sys.argv[1]).read_text())
    params = job["params"]
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    scenario = gv.Scenario(**P.scenario_kwargs(params))

    client = carla.Client(config.CARLA_HOST, config.CARLA_PORT)
    client.set_timeout(60.0)
    emit(phase="loading", progress=0.0)
    map_name = client.get_world().get_map().name      # e.g. Carla/Maps/Town04
    current_town = scenario.town if map_name.split("/")[-1] == scenario.town else None
    logging.info("CARLA %s, map %s (reuse=%s)", client.get_server_version(),
                 map_name, current_town is not None)

    last = {"t": 0.0}

    def progress(phase: str, frac: float) -> None:
        now = time.monotonic()
        if now - last["t"] >= 1.0 or frac == 0.0:
            last["t"] = now
            emit(phase=phase, progress=round(frac, 4))

    t0 = time.time()
    report = gv.run_scenario(
        client, scenario, out_dir, Path(gv.SUMO_DIR / "examples"),
        current_town=current_town, settle_after_load_s=30.0,
        visited_towns=set(), tm_port=config.TM_PORT, progress_cb=progress,
        carla_host=config.CARLA_HOST, carla_port=config.CARLA_PORT,
    )
    videos = report.get("videos") or []
    if not videos:
        emit(event="error", error="no camera could be placed (no ego vehicle in time)")
        return 3
    emit(event="done", raw_path=videos[0]["path"],
         frames=report.get("frames_per_camera", {}),
         metrics=report.get("ego_metrics"),
         sim_wall_s=round(time.time() - t0, 1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # report, then let the worker decide on retry
        logging.exception("render failed")
        emit(event="error", error=f"{type(exc).__name__}: {exc}")
        sys.exit(2)
