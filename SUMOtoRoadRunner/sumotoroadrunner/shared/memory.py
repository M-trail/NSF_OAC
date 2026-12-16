"""
File: shared/memory.py

Purpose:
- Keeps a record of each turn while the program runs: what was asked, which
  options were shown, and the network a build produced. The page's Last build
  card reads the latest completed build from here.

Main Functions:
- save_interaction(): saves one turn or completed network build.
- load_memory(): loads the records from memory.json.
- get_latest_completed_network_record(): the latest record with a built network.
- clear_all_memory_for_session(): clears this run's records, and any left behind
  by runs that have ended. Called at startup and at exit.

Notes:
- Memory is a local JSON file, not a database.
- Each running process owns temp/memory/session_<pid>, so two copies of the
  program never read or delete each other's records.
- A run killed before it could clean up is cleared at the next start instead.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from shapely.geometry import mapping

MEMORY_ROOT = Path(__file__).resolve().parents[2] / "temp" / "memory"
SESSION_DIR_PREFIX = "session_"

# One memory directory per running process, named after its pid, so a session
# reads and deletes only its own records.
SESSION_DIR = MEMORY_ROOT / f"{SESSION_DIR_PREFIX}{os.getpid()}"
MEMORY_PATH = SESSION_DIR / "memory.json"

MAX_MEMORY_ITEMS = 200


def _process_is_running(pid: int) -> bool:
    """Report whether a pid is still alive, without signalling it.

    os.kill(pid, 0) is not a liveness probe on Windows: every signal other than
    CTRL_C_EVENT and CTRL_BREAK_EVENT terminates the target process, so the check
    has to go through the Win32 API there.
    """
    if pid <= 0:
        return False

    if os.name == "nt":
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == still_active
            return True
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _session_dir_pid(path: Path) -> int:
    try:
        return int(path.name[len(SESSION_DIR_PREFIX):])
    except ValueError:
        return -1


def remove_stale_session_memory() -> None:
    """Delete memory left by sessions that are no longer running.

    atexit does not run when the console window is closed, so a killed session
    leaves its records on disk. They are cleared here at the next program start
    instead. A session that is still open is never touched.
    """
    if not MEMORY_ROOT.is_dir():
        return

    for entry in MEMORY_ROOT.iterdir():
        if entry == SESSION_DIR or not entry.name.startswith(SESSION_DIR_PREFIX):
            continue
        if not entry.is_dir():
            continue
        pid = _session_dir_pid(entry)
        if pid < 0 or _process_is_running(pid):
            continue
        shutil.rmtree(entry, ignore_errors=True)


def _compact_location_option(option: dict[str, Any]) -> dict[str, Any]:
    """Keep only JSON-safe location fields needed for later reuse."""
    keep_keys = {
        "display_name", "class", "type", "lat", "lon", "geojson", "boundingbox",
        "osm_type", "osm_id", "place_id", "importance",
    }
    return {k: v for k, v in option.items() if k in keep_keys}


def _compact_location_options(options: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not options:
        return []
    return [_compact_location_option(item) for item in options if isinstance(item, dict)]


def _json_safe(value: Any) -> Any:
    """Convert tuples and nested values into JSON-safe basic objects."""
    if isinstance(value, tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def compact_area_spec(area_spec: dict[str, Any] | None) -> dict[str, Any]:
    """Store an area spec in memory without keeping non-JSON-safe objects."""
    if not isinstance(area_spec, dict):
        return {}

    compact: dict[str, Any] = {}
    for key in ("area_mode", "label", "bbox", "center", "radius_m", "source"):
        if key in area_spec:
            compact[key] = _json_safe(area_spec.get(key))

    polygon = area_spec.get("polygon")
    if polygon is not None:
        try:
            compact["polygon_geojson"] = mapping(polygon)
        except Exception:
            pass

    return compact


def load_memory() -> list[dict[str, Any]]:
    if not MEMORY_PATH.exists():
        return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def write_memory(items: list[dict[str, Any]]) -> None:
    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_PATH.write_text(
        json.dumps(items[-MAX_MEMORY_ITEMS:], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def save_interaction(
    user_input: str,
    parsed_request: dict | None,
    previous_state: str,
    current_state: str,
    resolved_area: str = "",
    resolved_road: str = "",
    network_path: str = "",
    location_options: list[dict[str, Any]] | None = None,
    location_query: str = "",
    road_context: str = "",
    area_spec: dict[str, Any] | None = None,
    netconvert_options: list[str] | None = None,
) -> None:
    text = (user_input or "").strip()
    if not text:
        return
    compact_options = _compact_location_options(location_options)
    has_useful_context = bool(network_path or resolved_area or compact_options)
    if not has_useful_context:
        return

    request = parsed_request or {}
    record = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "user_input": text,
        "parsed_request": request,
        "previous_state": previous_state,
        "current_state": current_state,
        "intent": request.get("intent", ""),
        "area_mode": request.get("area_mode", ""),
        "place": request.get("place", ""),
        "places": request.get("places", []),
        "center": request.get("center", ""),
        "radius": request.get("radius", ""),
        "bbox": request.get("bbox", []),
        "road_request": request.get("road_request", ""),
        "resolved_area": resolved_area or "",
        "resolved_road": resolved_road or "",
        "network_path": network_path or "",
        "location_query": location_query or "",
        "location_options": compact_options,
        "road_context": road_context or "",
        "area_spec": compact_area_spec(area_spec),
        # The conversion characteristics the build asked for. Empty means the defaults.
        "netconvert_options": list(netconvert_options or []),
    }

    items = load_memory()
    items.append(record)
    write_memory(items)


def list_recent_memory(limit: int = 10) -> list[dict[str, Any]]:
    return list(reversed(load_memory()))[:limit]


def get_latest_completed_network_record() -> dict[str, Any] | None:
    """Return the latest memory record that contains a completed network and area spec."""
    for item in list_recent_memory(limit=MAX_MEMORY_ITEMS):
        if item.get("network_path") and item.get("area_spec"):
            return item
    return None


def clear_session_memory() -> None:
    """Clear this session's memory records. Other sessions are left alone."""
    try:
        MEMORY_PATH.unlink(missing_ok=True)
    except Exception:
        try:
            write_memory([])
        except Exception:
            pass

    try:
        SESSION_DIR.rmdir()
    except OSError:
        pass


def clear_all_memory_for_session() -> None:
    """Clear this run's records, and the records of runs that are no longer running."""
    try:
        clear_session_memory()
    except Exception:
        pass
    try:
        remove_stale_session_memory()
    except Exception:
        pass
