"""Paths and limits for the VTLAS on-demand simulation platform.

Every value can be overridden with an environment variable of the same name
prefixed by ``VTLAS_`` (e.g. ``VTLAS_PORT=9000``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _env(name: str, default):
    raw = os.environ.get("VTLAS_" + name)
    if raw is None:
        return default
    return type(default)(raw) if not isinstance(default, Path) else Path(raw)


HERE = Path(__file__).resolve().parent
# generate_videos.py and its presets (sibling folder by default).
GENERATOR_DIR = _env("GENERATOR_DIR", HERE.parent / "vtlas_videos")
WEB_DIR = HERE / "web"

DATA_DIR = _env("DATA", HERE / "data")
VIDEO_DIR = DATA_DIR / "videos"             # browser-ready H.264 mp4 + metrics json
TMP_DIR = DATA_DIR / "tmp"                  # raw renders before transcoding
LOG_DIR = DATA_DIR / "logs"                 # one log per render job
DB_PATH = DATA_DIR / "vtlas.db"

# Python interpreter that has the ``carla`` package (used only for rendering).
# Defaults to the interpreter running the worker.
CARLA_PYTHON = _env("CARLA_PYTHON", sys.executable)
SUMO_HOME = os.environ.get("SUMO_HOME", "/usr/share/sumo")

CARLA_HOST = _env("CARLA_HOST", "localhost")
CARLA_PORT = _env("CARLA_PORT", 2000)
TM_PORT = _env("TM_PORT", 8010)             # Traffic Manager port; any free port
CARLA_SETTLE_S = _env("CARLA_SETTLE_S", 120.0)  # wait after a CARLA (re)start

# On-demand render settings. Stored library clips are 120 s with a 90 s warmup;
# on-demand clips are shorter so a queued request finishes in minutes.
RENDER_WIDTH = _env("RENDER_WIDTH", 1280)
RENDER_HEIGHT = _env("RENDER_HEIGHT", 720)
RENDER_FPS = _env("RENDER_FPS", 20)
STEP_LENGTH = _env("STEP_LENGTH", 0.05)
WARMUP_S = _env("WARMUP_S", 60.0)
DURATION_S = _env("DURATION_S", 60.0)
RENDER_TIMEOUT_S = _env("RENDER_TIMEOUT_S", 45 * 60)
MAX_ATTEMPTS = _env("MAX_ATTEMPTS", 2)

# A render is accepted only if the video is at least this fraction of the
# requested duration (guards against the 3-frame clips seen in the batch run).
MIN_VALID_FRACTION = _env("MIN_VALID_FRACTION", 0.8)
LIBRARY_MIN_DURATION_S = _env("LIBRARY_MIN_DURATION_S", 5.0)

# Web server
HOST = _env("HOST", "127.0.0.1")
PORT = _env("PORT", 8765)
MAX_QUEUE = _env("MAX_QUEUE", 30)            # queued + running jobs, all users
MAX_ACTIVE_PER_CLIENT = _env("MAX_ACTIVE_PER_CLIENT", 2)
WORKER_STALE_S = _env("WORKER_STALE_S", 30.0)
DEFAULT_RENDER_ESTIMATE_S = _env("DEFAULT_RENDER_ESTIMATE_S", 480.0)


def ensure_dirs() -> None:
    for d in (DATA_DIR, VIDEO_DIR, TMP_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
