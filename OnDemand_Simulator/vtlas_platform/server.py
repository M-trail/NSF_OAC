#!/usr/bin/env python3
"""HTTP server for the VTLAS on-demand simulation page (stdlib only).

    python3 server.py [--host 0.0.0.0] [--port 8765]

API
---
GET  /api/options        form schema + defaults + platform status
GET  /api/status         worker / simulator / queue status
POST /api/simulate       body: parameters -> stored result or a queued job
GET  /api/jobs/<id>      job progress; includes the video once finished
GET  /videos/<key>.mp4   H.264 clip (supports HTTP Range for seeking)
GET  /                   the page (web/)
"""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import re
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
import params as P  # noqa: E402
import store  # noqa: E402

LOG = logging.getLogger("vtlas.server")
VIDEO_RE = re.compile(r"^/videos/([0-9a-f]{20})\.mp4$")
JOB_RE = re.compile(r"^/api/jobs/(\d+)$")
TRUST_PROXY = False

# Rough share of a render's wall time spent in each phase (for one progress bar).
PHASE_SPAN = {"queued": (0.0, 0.0), "starting": (0.0, 0.02), "loading": (0.02, 0.05),
              "warmup": (0.05, 0.50), "record": (0.50, 0.92), "encoding": (0.92, 1.0),
              "done": (1.0, 1.0)}


def overall_progress(phase: str, p: float) -> float:
    a, b = PHASE_SPAN.get(phase or "", (0.0, 0.0))
    return round(a + (b - a) * max(0.0, min(1.0, p or 0.0)), 3)


def avg_render_s() -> float:
    xs = store.recent_render_seconds()
    return sum(xs) / len(xs) if xs else config.DEFAULT_RENDER_ESTIMATE_S


def platform_status() -> Dict[str, Any]:
    meta = store.get_meta()
    hb = meta.get("worker_heartbeat") or 0
    worker_online = (time.time() - hb) < config.WORKER_STALE_S
    counts = store.active_counts("")
    return {
        "worker_online": worker_online,
        "simulator_online": bool(worker_online and meta.get("carla_online")),
        "jobs_active": counts["total"],
        "stored_runs": store.count_videos(),
        "avg_render_s": round(avg_render_s()),
    }


def video_payload(v: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "url": f"videos/{v['file']}",  # relative: works under a proxy sub-path
        "source": v["source"],
        "simulated_at": v["simulated_at"],
        "duration_s": round(v["duration_s"], 1),
        "render_s": round(v["render_s"]) if v.get("render_s") else None,
        "metrics": v.get("metrics"),
        "details": P.describe(v["params"]),
    }


def job_payload(job: Dict[str, Any]) -> Dict[str, Any]:
    if job["state"] == "done":
        v = store.get_video(job["key"])
        if v is not None and (config.VIDEO_DIR / v["file"]).is_file():
            return {"state": "ready", "job_id": job["id"], "key": job["key"],
                    "video": video_payload(v)}
        return {"state": "failed", "job_id": job["id"], "key": job["key"],
                "error": "This result is no longer stored. Run the simulation again."}
    out: Dict[str, Any] = {
        "state": job["state"], "job_id": job["id"], "key": job["key"],
        "phase": job["phase"], "attempt": job["attempts"],
        "progress": overall_progress(job["phase"], job["progress"]),
        "details": P.describe(job["params"]),
    }
    avg = avg_render_s()
    if job["state"] == "queued":
        pos = store.queue_position(job["id"])
        running = store.running_job()
        left_running = 0.0
        if running is not None:
            left_running = avg * (1 - overall_progress(running["phase"], running["progress"]))
        out["position"] = pos
        out["eta_s"] = round(left_running + pos * avg)
    elif job["state"] == "running":
        out["eta_s"] = round(avg * (1 - out["progress"]))
        out["elapsed_s"] = round(time.time() - (job["started_at"] or time.time()))
    elif job["state"] == "failed":
        # The detailed error stays in the database and data/logs/job<id>.log;
        # visitors get a message without server paths or tracebacks.
        out["error"] = ("The simulation could not be completed on the server. "
                        "Please try again, or try different settings.")
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "VTLAS/1.0"

    # ------------------------------------------------------------ helpers
    def log_message(self, fmt: str, *args: Any) -> None:
        if self.path.startswith("/api/simulate"):
            LOG.info("%s %s", self.client_id(), fmt % args)

    def client_id(self) -> str:
        if TRUST_PROXY:
            # Cloudflare sets CF-Connecting-IP itself, so a visitor cannot forge it.
            cf = self.headers.get("CF-Connecting-IP", "").strip()
            if cf:
                return cf
            # Otherwise use the address our own proxy appended (the last entry);
            # earlier entries come from the visitor and can be forged.
            fwd = self.headers.get("X-Forwarded-For", "")
            if fwd:
                return fwd.split(",")[-1].strip()
        return self.client_address[0]

    def send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def error_json(self, status: int, msg: str) -> None:
        self.send_json({"error": msg}, status)

    # ------------------------------------------------------------- routes
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/options":
                return self.send_json({"schema": P.schema(), "status": platform_status()})
            if path == "/api/status":
                return self.send_json(platform_status())
            m = JOB_RE.match(path)
            if m:
                job = store.get_job(int(m.group(1)))
                if job is None:
                    return self.error_json(404, "no such job")
                return self.send_json(job_payload(job))
            m = VIDEO_RE.match(path)
            if m:
                return self.send_file(config.VIDEO_DIR / f"{m.group(1)}.mp4", ranged=True)
            return self.send_static(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            LOG.exception("GET %s failed", path)
            self.error_json(500, "internal error")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path != "/api/simulate":
            return self.error_json(404, "not found")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 10_000:
                return self.error_json(413, "request too large")
            raw = json.loads(self.rfile.read(length) or b"{}")
            prm = P.normalize(raw)
        except ValueError as exc:
            return self.error_json(400, str(exc))
        try:
            key = P.cache_key(prm)
            v = store.get_video(key)
            if v is not None:
                return self.send_json({"state": "ready", "key": key, "video": video_payload(v)})
            existing = store.active_job_for_key(key)
            if existing is None:
                counts = store.active_counts(self.client_id())
                if counts["client"] >= config.MAX_ACTIVE_PER_CLIENT:
                    return self.error_json(429, "You already have simulations in the queue. "
                                                "Please wait for them to finish.")
                if counts["total"] >= config.MAX_QUEUE:
                    return self.error_json(429, "The simulation queue is full. Please try again later.")
            job = store.enqueue(key, prm, self.client_id())
            return self.send_json(job_payload(job), 202)
        except Exception:
            LOG.exception("simulate failed")
            return self.error_json(500, "internal error")

    # -------------------------------------------------------------- files
    def send_static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        target = (config.WEB_DIR / path.lstrip("/")).resolve()
        if config.WEB_DIR.resolve() not in target.parents or not target.is_file():
            return self.error_json(404, "not found")
        self.send_file(target, ranged=False)

    def _range(self, size: int) -> Optional[Tuple[int, int]]:
        hdr = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)$", hdr.strip())
        if not m or (m.group(1) == "" and m.group(2) == ""):
            return None
        if m.group(1) == "":                       # suffix range: last N bytes
            n = int(m.group(2))
            return max(0, size - n), size - 1
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
        return start, min(end, size - 1)

    def send_file(self, file: Path, ranged: bool) -> None:
        if not file.is_file():
            return self.error_json(404, "not found")
        size = file.stat().st_size
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        rng = self._range(size) if ranged else None
        if rng is not None and (rng[0] >= size or rng[0] > rng[1]):
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        start, end = rng if rng is not None else (0, size - 1)
        self.send_response(206 if rng is not None else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(end - start + 1))
        if ranged:
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-cache")
        if rng is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with file.open("rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(256 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def main() -> int:
    global TRUST_PROXY
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=config.HOST)
    ap.add_argument("--port", type=int, default=config.PORT)
    ap.add_argument("--trust-proxy", action="store_true",
                    help="identify visitors by CF-Connecting-IP / X-Forwarded-For "
                         "(only behind your own proxy or a Cloudflare tunnel)")
    args = ap.parse_args()
    TRUST_PROXY = args.trust_proxy
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config.ensure_dirs()
    store.init()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    LOG.info("serving on http://%s:%d", args.host, args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
