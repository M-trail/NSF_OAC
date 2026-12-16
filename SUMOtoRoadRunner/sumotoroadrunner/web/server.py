"""
File: web/server.py

Purpose:
- Serves SUMOtoRoadRunner's browser UI. Two modes:
  - Generation: an area and road classes filled in on a form become a SUMO
    network and a matching OpenDRIVE (.xodr) file (sumotoroadrunner/flow/).
  - Simulation: a built network, a traffic schedule, a SUMO run, and that run
    filmed in RoadRunner, with a page showing the two side by side
    (sumotoroadrunner/simulation/).

Flow:
- One process is one session: the server holds a single SessionState behind a
  lock and refuses a second turn while one is running.
- The form goes to turns.run_selection_turn(). When the program asks a question
  (which place, which roads), the page shows the options as buttons and the
  number of the one picked goes to turns.run_choice_turn().
- ui.CollectingSink records what the turn said, and the on_event callback writes
  each event to the response as it happens. That is what lets a build report
  progress while RoadRunner or netconvert is still running.

Endpoints:
- GET  /                    the page
- GET  /api/status          environment check, taken once at startup
- GET  /api/options         the conversion characteristics, from generation/netconvert.py
- GET  /api/session         the session's question on screen and the last build's files
- GET  /api/freshness       whether the page and the server run the code on disk
- POST /api/selection       the Generation form; streams newline-delimited JSON
- POST /api/choose          the option picked for the question on screen; streams the same events
- POST /api/ping            the page saying it is still open
- POST /api/leaving         the page saying it is closing
- POST /api/quit            stop the server
- GET  /output/<name>       a generated file; add ?preview=1 for a scaled image,
                            or ?preview=big for the sharper one the popup zooms
- GET  /api/simulation      Simulation mode: the networks that can be run, the
                            defaults, and the last run's files
- POST /api/simulate        one simulation (schedule, SUMO, RoadRunner videos,
                            side-by-side page); streams the same events as a turn
- GET  /simulations/<path>  a file of a run, with byte ranges, so the page can
                            seek in a video

Notes:
- Standard library plus Pillow (for the preview images).
- Bound to 127.0.0.1. This is a local tool, not a service.
- A turn holds the session lock and a build can hold it for minutes, so every
  other route works beside one: /api/session, /api/ping, /api/status and
  /api/quit answer while a build runs, and only a second turn is refused (409).
- Launched from SUMOtoRoadRunner.bat there is no console window to close, so the
  page has to be able to stop the server: Quit does it directly, and a page that
  has stopped pinging stops it too. Without that, closing the browser would leave
  a server nobody can see. The timeout never fires mid-build, because a turn
  holds the session lock.
"""

from __future__ import annotations

import json
import os
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from ..shared import ui
from ..shared.environment import check_environment
from ..shared.memory import clear_all_memory_for_session, get_latest_completed_network_record
from ..generation.netconvert import (
    NETCONVERT_BASE_FLAGS,
    NETCONVERT_TOGGLES,
    NETCONVERT_TOGGLE_ORDER,
)
from ..generation.road_filter import ROAD_PROFILES, SAFE_HIGHWAYS
from ..shared.paths import get_default_out_dir
from ..flow.turns import run_choice_turn, run_selection_turn
from ..shared.state import SessionState
from ..simulation import runs as sim_runs
from ..simulation import schedule as sim_schedule

# The launcher (SUMOtoRoadRunner.bat) uses the same port.
DEFAULT_PORT = 8767

STATIC_DIR = Path(__file__).resolve().parent / "static"
# The page is index.html plus its stylesheet and script, served by these names.
PAGE_FILES = ("index.html", "style.css", "app.js")
PAGE_ASSETS = ("/style.css", "/app.js")
PREVIEW_WIDTH = 1600
# The copy the Last build popup swaps in once it arrives, as its longest side.
# The 1600px preview goes soft from about 2x, and the original is 11,000px and
# over 100 MB. 4000 takes 6-10 s to make once on a city overlay; 6000 took 40 s.
PREVIEW_BIG_SIDE = 4000
# One lock per cached copy, so two requests for the same picture make it once.
_PREVIEW_LOCKS: dict[str, threading.Lock] = {}
_PREVIEW_LOCKS_GUARD = threading.Lock()
# How long after the page says it is closing before the server stops. Long
# enough for a reload to come back and cancel it, short enough that closing the
# window is over by the time the user looks again.
LEAVE_GRACE = 2.0
# The backstop for a browser that was killed rather than closed. It stays long
# because a backgrounded tab has its ping timer throttled by the browser, and
# that user has not gone anywhere.
IDLE_TIMEOUT = 90.0
WATCH_INTERVAL = 1.0
PREVIEW_QUALITY = 82

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    # Not shown in the browser: a city's .xodr runs to tens of megabytes of XML,
    # and the file is meant for RoadRunner and other OpenDRIVE tools, so it is downloaded.
    ".xodr": "application/octet-stream",
    ".mp4": "video/mp4",
    ".sumocfg": "application/xml; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
}
# Files of a run are sent in pieces of this size, so an 80 MB video is not read whole.
FILE_CHUNK = 1 << 20


class WebSession:
    """One session for one running server, guarded so turns cannot overlap."""

    def __init__(self) -> None:
        self.state = SessionState()
        self.lock = threading.Lock()
        self.environment_ok = False
        self.server = None
        self.seen_page = False
        self.last_ping = time.monotonic()
        self.left_at: float | None = None
        self.stopping = False

    def touch(self) -> None:
        """A page asked for something, so a page is there."""
        self.seen_page = True
        self.last_ping = time.monotonic()
        # Any sign of a live page cancels a pending goodbye. A reload fires
        # pagehide and then immediately asks for the page again, and that is
        # not someone closing the program.
        self.left_at = None

    def keep_awake(self) -> None:
        """Work is happening. Not the same as a page being there.

        A build reports progress whether or not anyone is still watching, so
        this must not cancel a goodbye: closing the window during a build lets
        the build finish and then stops the server, rather than keeping it alive
        on the strength of its own output.
        """
        self.last_ping = time.monotonic()

    def page_left(self) -> None:
        """The page said it is going away, rather than merely going quiet."""
        self.left_at = time.monotonic()

    def stop(self) -> None:
        if self.stopping or self.server is None:
            return
        self.stopping = True
        threading.Thread(target=self.server.shutdown, daemon=True).start()


SESSION = WebSession()


# =========================
# WHAT THE PAGE NEEDS TO KNOW
# =========================

def option_catalog() -> list[dict[str, object]]:
    return [
        {
            "key": key,
            "on": " ".join(NETCONVERT_TOGGLES[key]["on_flags"]) or "(no flag)",
            "off": " ".join(NETCONVERT_TOGGLES[key]["off_flags"]) or "(no flag)",
            "on_description": NETCONVERT_TOGGLES[key]["on_description"],
            "off_description": NETCONVERT_TOGGLES[key]["off_description"],
            # The page ticks these, so what it shows is what a build with nothing
            # further selected actually converts with.
            "default_on": bool(NETCONVERT_TOGGLES[key]["default_on"]),
        }
        for key in NETCONVERT_TOGGLE_ORDER
    ]


def last_build_files() -> list[dict[str, object]]:
    """Every file the most recent completed build wrote, newest build only.

    The net.xml path comes from session memory rather than from the state, which
    clears its build carriers at the end of every turn. The siblings are found by
    the shared output prefix, which is exactly what that prefix is for.
    """
    record = get_latest_completed_network_record() or {}
    net_path = str(record.get("network_path") or "")
    if not net_path:
        return []

    out_dir = Path(net_path).parent
    prefix = Path(net_path).name
    for suffix in (".net.xml",):
        if prefix.endswith(suffix):
            prefix = prefix[: -len(suffix)]

    files = []
    try:
        for path in sorted(out_dir.glob(prefix + "*")):
            stat = path.stat()
            files.append({
                "name": path.name,
                "size": stat.st_size,
                "image": path.suffix.lower() == ".png",
                # <name>.osm_overlay_full.png: the OSM roads alone. Listed with
                # the rest, but the page's picture stays the OSM + SUMO one.
                "osm_only": path.name.endswith(".osm_overlay_full.png"),
                # The edits share the build's prefix, so their overlays are
                # listed here too, and the page shows the newest one.
                "mtime": stat.st_mtime,
            })
    except OSError:
        return []
    return files


def road_option_rows(keys: list[str]) -> list[dict[str, str]]:
    rows = []
    for key in keys or []:
        spec = ROAD_PROFILES.get(key)
        if not spec:
            continue
        bases = []
        for highway in spec["highways"]:
            base = highway[: -len("_link")] if highway.endswith("_link") else highway
            if base not in bases:
                bases.append(base)
        rows.append({
            "key": key,
            "summary": ", ".join(bases),
            "highways": list(spec["highways"]),
        })
    return rows


def session_snapshot() -> dict[str, object]:
    state = SESSION.state
    return {
        "type": "state",
        "mode": state.mode.value,
        "area": state.selected_area_label or "",
        "location_options": [
            option.get("display_name", "") for option in state.location_options
        ],
        "road_options": road_option_rows(state.road_options),
        "files": last_build_files(),
    }


def simulation_snapshot() -> dict[str, object]:
    """What Simulation mode shows: the networks it can run, its defaults, and the last run."""
    return {
        "type": "simulation",
        "networks": sim_runs.networks(),
        "defaults": {
            "vehicles_per_hour": sim_schedule.DEFAULT_VEHICLES_PER_HOUR,
            "minutes": sim_schedule.DEFAULT_MINUTES,
            "seed": sim_schedule.DEFAULT_SEED,
            "video_start_min": sim_schedule.DEFAULT_VIDEO_START_MIN,
            "video_seconds": sim_schedule.DEFAULT_VIDEO_SECONDS,
            "max_video_seconds": sim_schedule.MAX_VIDEO_SECONDS,
        },
        "last_run": sim_runs.last_run(),
    }


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """(first, last) byte of a single "bytes=a-b" range within SIZE, or None when there is no usable one. A
    browser seeking in a video asks for "bytes=N-"; "bytes=-N" is the last N bytes."""
    header = (header or "").strip()
    if not header.startswith("bytes=") or "," in header:
        return None
    first, _, last = header[len("bytes="):].partition("-")
    try:
        if first == "":
            n = int(last)
            if n <= 0:
                return None
            return max(0, size - n), size - 1
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    end = min(end, size - 1)
    if start > end or start >= size:
        return None
    return start, end


# When this process imported its code. Anything on disk newer than this is not
# what is running.
STARTED_AT = time.time()


def freshness() -> dict[str, object]:
    """Whether the page and the server are running the code that is on disk.

    Both hold on to what they were given: a browser keeps the JavaScript it
    loaded until the page is reloaded, and this process keeps the Python it
    imported until it is restarted. Editing the files changes neither. That is
    ordinary and usually harmless, and it is very confusing while the code is
    being changed underneath a screen somebody is watching - so it is reported
    rather than left to be deduced.
    """
    # The page is three files, and a browser holds on to all of them: the
    # newest of the three is when the page on disk last changed.
    page_at = 0.0
    for name in PAGE_FILES:
        try:
            page_at = max(page_at, (STATIC_DIR / name).stat().st_mtime)
        except OSError:
            pass

    newest = 0.0
    which = ""
    package = Path(__file__).resolve().parent.parent
    for item in package.rglob("*.py"):
        if "__pycache__" in item.parts:
            continue
        try:
            when = item.stat().st_mtime
        except OSError:
            continue
        if when > newest:
            newest, which = when, item.name
    return {
        # Which copy of the program this is. A server left running from another
        # copy of the folder has nothing newer on ITS disk - so without this,
        # launching the new copy kept the old server and every change in the new
        # folder looked like it had not worked. ensure_fresh compares it with its
        # own folder.
        "project_root": str(package.parent),
        "page_written_at": round(page_at, 3),
        "server_started_at": round(STARTED_AT, 3),
        "server_is_stale": newest > STARTED_AT,
        "newest_file": which if newest > STARTED_AT else "",
        "newest_file_age_s": round(max(0.0, newest - STARTED_AT), 1),
    }


# =========================
# HTTP
# =========================

class Handler(BaseHTTPRequestHandler):
    server_version = "SUMOtoRoadRunner"

    def log_message(self, fmt, *args):  # noqa: A003 - quiet console
        return

    # ---- helpers ----

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            pass

    def _send_json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except (ValueError, UnicodeDecodeError):
            return {}

    # ---- routes ----

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlparse(self.path)
        route = parsed.path

        if route in ("/", "/index.html"):
            self._send_static("index.html")
            return
        if route in PAGE_ASSETS:
            self._send_static(route[1:])
            return
        if route == "/api/freshness":
            SESSION.touch()
            self._send_json(200, freshness())
            return
        if route == "/api/status":
            self._send_json(200, {
                "environment_ok": SESSION.environment_ok,
                "output_dir": get_default_out_dir(),
                # The page asks for ?preview=big only when this is here. A server
                # from before it existed answers that with the whole original.
                "big_preview": PREVIEW_BIG_SIDE,
            })
            return
        if route == "/api/options":
            self._send_json(200, {
                "options": option_catalog(),
                # netconvert's fixed settings, which a build uses when roadrunner
                # is unticked. They are shown, not offered as choices.
                "base": " ".join(NETCONVERT_BASE_FLAGS),
                "roads": road_option_rows(list(ROAD_PROFILES)),
                "highways": list(SAFE_HIGHWAYS),
            })
            return
        if route == "/api/session":
            SESSION.touch()
            self._send_json(200, session_snapshot())
            return
        if route.startswith("/output/"):
            self._send_output(unquote(route[len("/output/"):]),
                              parse_qs(parsed.query).get("preview", [""])[0])
            return
        if route == "/api/simulation":
            SESSION.touch()
            self._send_json(200, simulation_snapshot())
            return
        if route.startswith("/simulations/"):
            path = sim_runs.resolve(unquote(route[len("/simulations/"):]))
            if path is None:
                self._send_json(404, {"error": "not found"})
                return
            self._send_file(path)
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        route = urlparse(self.path).path
        if route == "/api/ping":
            SESSION.touch()
            self._send_json(200, {"ok": True})
            return
        if route == "/api/leaving":
            # sendBeacon during pagehide. It cannot wait for an answer and does
            # not read one, so this only records the goodbye; the watchdog
            # decides, after a grace period, whether it was a close or a reload.
            SESSION.page_left()
            self._send_json(200, {"ok": True})
            return
        if route == "/api/quit":
            self._send_json(200, {"stopping": True, "result": []})
            SESSION.stop()
            return
        if route == "/api/selection":
            self._stream_turn(self._read_json(), choice=False)
            return
        if route == "/api/choose":
            self._stream_turn(self._read_json(), choice=True)
            return
        if route == "/api/simulate":
            self._stream_simulation(self._read_json())
            return
        self._send_json(404, {"error": "not found"})

    # ---- static and generated files ----

    def _send_static(self, name: str) -> None:
        path = STATIC_DIR / name
        if not path.is_file():
            self._send_json(404, {"error": "not found"})
            return
        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, path.read_bytes(), content_type)

    def _send_output(self, name: str, preview: str = "") -> None:
        """Serve one generated file by name. Names only, never paths."""
        if not name or "/" in name or "\\" in name or name.startswith("."):
            self._send_json(400, {"error": "bad file name"})
            return
        out_dir = Path(get_default_out_dir()).resolve()
        path = (out_dir / name).resolve()
        if path.parent != out_dir or not path.is_file():
            self._send_json(404, {"error": "not found"})
            return

        if preview in ("1", "big") and path.suffix.lower() == ".png":
            preview_bytes, preview_type = self._preview_image(path, big=preview == "big")
            if preview_bytes is not None:
                self._send(200, preview_bytes, preview_type)
                return
            # The popup already shows the small copy and only wanted a sharper
            # one. Falling through would hand it the 100 MB original instead.
            if preview == "big":
                self._send_json(503, {"error": "no sharper copy could be made"})
                return

        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, path.read_bytes(), content_type)

    def _send_file(self, path: Path) -> None:
        """A run's file, in pieces, answering a byte range when one is asked for: without that a browser can
        play a video but not jump to a moment in it, and the page's slider is that jump."""
        size = path.stat().st_size
        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        wanted = parse_range(self.headers.get("Range", ""), size) if self.headers.get("Range") else None
        if self.headers.get("Range") and wanted is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        first, last = wanted if wanted else (0, size - 1)
        self.send_response(206 if wanted else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if wanted:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        left = last - first + 1
        try:
            with open(path, "rb") as handle:
                handle.seek(first)
                while left > 0:
                    chunk = handle.read(min(FILE_CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass                        # a seek drops the request it no longer needs

    @staticmethod
    def _preview_image(path: Path, big: bool = False) -> tuple[bytes | None, str]:
        """A viewable copy of an overlay.

        The originals run to tens of megabytes - one full-area PNG here is 74 MB -
        which no page should be asked to load. WebP at this width lands around a
        hundredth of that and still reads. The result is cached next to the
        temporary files, keyed on the source being no newer than the copy.

        `big` is the popup's copy: PREVIEW_BIG_SIDE on the longest side rather
        than PREVIEW_WIDTH across, so it stays sharp when zoomed.

        Written to a temporary name and renamed into place, under a lock per
        copy: making the big one takes seconds, and a second request arriving in
        that time must neither start a second resize nor read a half-written file.
        """
        cache = Path(os.environ.get("TEMP") or ".") / "sumotoroadrunner_previews"
        tag = f"big{PREVIEW_BIG_SIDE}" if big else str(PREVIEW_WIDTH)
        for suffix, fmt, content_type in ((".webp", "WEBP", "image/webp"),
                                          (".png", "PNG", "image/png")):
            cached = cache / f"{path.stem}.{tag}{suffix}"
            partial = cached.with_name(f"{cached.name}.{os.getpid()}.part")
            with _PREVIEW_LOCKS_GUARD:
                lock = _PREVIEW_LOCKS.setdefault(str(cached), threading.Lock())
            with lock:
                try:
                    if cached.is_file() and cached.stat().st_mtime >= path.stat().st_mtime:
                        return cached.read_bytes(), content_type
                    from PIL import Image

                    cache.mkdir(parents=True, exist_ok=True)
                    with Image.open(path) as image:
                        if big:
                            scale = PREVIEW_BIG_SIDE / max(image.width, image.height)
                        else:
                            scale = PREVIEW_WIDTH / image.width
                        if scale < 1:
                            size = (round(image.width * scale), round(image.height * scale))
                            # reducing_gap shrinks by whole factors first, which is
                            # most of the time saved on an 11,000px original.
                            image = image.resize(size, Image.LANCZOS, reducing_gap=3.0)
                        if fmt == "WEBP":
                            image.convert("RGB").save(partial, format=fmt, quality=PREVIEW_QUALITY, method=4)
                        else:
                            image.save(partial, format=fmt, optimize=True)
                    os.replace(partial, cached)
                    return cached.read_bytes(), content_type
                except Exception:
                    try:
                        partial.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
        return None, ""

    # ---- one turn ----

    def _stream_turn(self, payload: dict, choice: bool) -> None:
        index = 0
        if choice:
            try:
                index = int(payload.get("index"))
            except (TypeError, ValueError):
                self._send_json(400, {"error": "choose an option by its number"})
                return

        SESSION.touch()
        if not SESSION.lock.acquire(blocking=False):
            self._send_json(409, {"error": "a build is already running in this session"})
            return

        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            broken = threading.Event()

            def emit(event: dict) -> None:
                if broken.is_set():
                    return
                try:
                    self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionAbortedError, ValueError):
                    broken.set()

            state = SESSION.state
            sink = ui.CollectingSink(on_event=lambda event: (SESSION.keep_awake(), emit(event))[1])
            try:
                with ui.use_sink(sink):
                    if choice:
                        run_choice_turn(state, index)
                    else:
                        run_selection_turn(state, payload)
            except Exception as exc:  # a failed build is a result the page must show
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            emit(session_snapshot())
        finally:
            SESSION.lock.release()

    # ---- one simulation ----

    def _stream_simulation(self, payload: dict) -> None:
        """Simulation mode's one turn. It holds the same lock as a build: both drive RoadRunner, and a build
        closes any RoadRunner running when it starts."""
        try:
            schedule = sim_schedule.Schedule(
                vehicles_per_hour=int(float(payload.get("vehicles_per_hour") or sim_schedule.DEFAULT_VEHICLES_PER_HOUR)),
                minutes=float(payload.get("minutes") or sim_schedule.DEFAULT_MINUTES),
                seed=int(float(payload.get("seed") if payload.get("seed") not in (None, "") else sim_schedule.DEFAULT_SEED)))
            window = sim_schedule.VideoWindow(
                start_s=60.0 * float(payload.get("video_start_min") if payload.get("video_start_min") not in (None, "")
                                     else sim_schedule.DEFAULT_VIDEO_START_MIN),
                seconds=float(payload.get("video_seconds") or sim_schedule.DEFAULT_VIDEO_SECONDS))
            window.check_against(schedule)
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": str(exc)})
            return
        prefix = str(payload.get("network") or "").strip()
        if not prefix:
            self._send_json(400, {"error": "choose a network"})
            return

        SESSION.touch()
        if not SESSION.lock.acquire(blocking=False):
            self._send_json(409, {"error": "a build or a simulation is already running in this session"})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            broken = threading.Event()

            def emit(event: dict) -> None:
                if broken.is_set():
                    return
                try:
                    self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionAbortedError, ValueError):
                    broken.set()

            sink = ui.CollectingSink(on_event=lambda event: (SESSION.keep_awake(), emit(event))[1])
            try:
                # imported here, so a server without grpc still starts and builds networks
                from ..simulation.pipeline import run_simulation

                with ui.use_sink(sink):
                    run_simulation(prefix, schedule, window)
            except Exception as exc:  # a failed run is a result the page must show
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            emit(simulation_snapshot())
        finally:
            SESSION.lock.release()


# =========================
# ENTRY POINT
# =========================

def _watch_for_an_abandoned_page() -> None:
    """Stop once the page that opened this server has gone away.

    Two ways of noticing, because they are not the same thing.

    The page says so. Closing the tab or the window fires pagehide, which
    beacons /api/leaving, and the server stops a couple of seconds later. The
    delay is what tells a close apart from a reload: a reload fires pagehide
    too, and then asks for the page again inside that window, which cancels it.

    Or the page goes quiet. That is the backstop for a browser that was killed
    rather than closed, so it can afford to be slow - and it has to be, because
    a backgrounded tab has its timers throttled and stops pinging on time while
    the user is still very much coming back.

    Neither fires while a turn holds the session lock: a long netconvert must
    not be cut short because the browser happened to be quiet.
    """
    while not SESSION.stopping:
        time.sleep(WATCH_INTERVAL)
        if not SESSION.seen_page or SESSION.lock.locked():
            continue

        left_at = SESSION.left_at
        if left_at is not None and time.monotonic() - left_at >= LEAVE_GRACE:
            print("The page was closed. Stopping.")
            SESSION.stop()
            return

        if time.monotonic() - SESSION.last_ping >= IDLE_TIMEOUT:
            print("No page has been in touch for a long time. Stopping.")
            SESSION.stop()
            return


def serve(host: str = "127.0.0.1", port: int = DEFAULT_PORT,
          open_browser: bool = True) -> None:
    SESSION.state = SessionState(open_gui=False)

    clear_all_memory_for_session()
    SESSION.environment_ok = check_environment()

    server = ThreadingHTTPServer((host, port), Handler)
    SESSION.server = server
    threading.Thread(target=_watch_for_an_abandoned_page, daemon=True).start()
    url = f"http://{host}:{server.server_port}"
    print(f"\n[SUMOtoRoadRunner] Browser UI on {url}")
    print("Stop it from the page. Ctrl+C also works when this window is visible." + chr(10))
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping...\n")
    finally:
        server.server_close()
        clear_all_memory_for_session()
