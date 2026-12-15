#!/usr/bin/env python3
"""Render worker: takes queued jobs one at a time and simulates them.

There is one CARLA server, so jobs run strictly one after another. Each job
runs render_job.py in a child process (under the carla venv) so a CARLA
client crash cannot take the worker down.

    python3 worker.py            # run forever
    python3 worker.py --once     # process at most one job, then exit
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
import store  # noqa: E402
import transcode  # noqa: E402

LOG = logging.getLogger("vtlas.worker")
MARK = "@@VTLAS "


def carla_reachable() -> bool:
    """True if something is LISTENing on the CARLA RPC port.

    Never probe the port by connecting: CARLA 0.9.15's RPC server can die
    with "close: Bad file descriptor" (SIGSEGV) when a client connects and
    drops right away. The kernel's socket table is read instead.
    """
    if config.CARLA_HOST not in ("localhost", "127.0.0.1", "::1"):
        return True     # remote server: cannot see its sockets; rely on render errors
    want = f":{config.CARLA_PORT:04X}"
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as fh:
                next(fh)
                for line in fh:
                    parts = line.split()
                    if parts[1].endswith(want) and parts[3] == "0A":   # 0A = LISTEN
                        return True
        except OSError:
            continue
    return False


class Heartbeat(threading.Thread):
    """Publishes worker liveness + simulator reachability every few seconds."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.current_job: Optional[int] = None

    def run(self) -> None:
        while True:
            try:
                store.set_meta(worker_heartbeat=time.time(),
                               carla_online=carla_reachable(),
                               current_job=self.current_job)
            except Exception:
                LOG.exception("heartbeat failed")
            time.sleep(5)


def run_render(job: Dict[str, Any]) -> Dict[str, Any]:
    """Run render_job.py for one job; returns the final @@VTLAS event."""
    job_dir = config.TMP_DIR / f"job{job['id']}"
    if job_dir.exists():
        shutil.rmtree(job_dir)
    job_dir.mkdir(parents=True)
    spec = job_dir / "job.json"
    spec.write_text(json.dumps({"params": job["params"], "out_dir": str(job_dir)}))
    log_path = config.LOG_DIR / f"job{job['id']}.log"

    env = dict(os.environ, SUMO_HOME=config.SUMO_HOME, PYTHONUNBUFFERED="1")
    final: Dict[str, Any] = {"event": "error", "error": "renderer exited without a result"}
    with log_path.open("a") as log:
        log.write(f"\n===== attempt {job['attempts']} at {time.ctime()} =====\n")
        log.flush()
        proc = subprocess.Popen(
            [config.CARLA_PYTHON, str(HERE / "render_job.py"), str(spec)],
            stdout=subprocess.PIPE, stderr=log, text=True, env=env, cwd=str(HERE))
        deadline = time.monotonic() + config.RENDER_TIMEOUT_S
        killer = threading.Timer(config.RENDER_TIMEOUT_S, proc.kill)
        killer.start()
        try:
            for line in proc.stdout:
                if not line.startswith(MARK):
                    log.write(line)
                    continue
                try:
                    ev = json.loads(line[len(MARK):])
                except ValueError:
                    continue
                if "phase" in ev:
                    store.update_progress(job["id"], ev["phase"], float(ev.get("progress", 0)))
                if ev.get("event") in ("done", "error"):
                    final = ev
            proc.wait()
        finally:
            killer.cancel()
        if time.monotonic() > deadline:
            final = {"event": "error", "error": f"render timed out after {config.RENDER_TIMEOUT_S}s"}
        elif proc.returncode != 0 and final.get("event") == "done":
            final = {"event": "error", "error": f"renderer exited with code {proc.returncode}"}
    final["job_dir"] = str(job_dir)
    return final


def finalize(job: Dict[str, Any], result: Dict[str, Any]) -> None:
    """Transcode + validate the raw render and register it in the cache."""
    raw = Path(result["raw_path"])
    info = transcode.probe(raw)
    expected = config.DURATION_S
    if info is None or info["duration_s"] < config.MIN_VALID_FRACTION * expected:
        got = 0.0 if info is None else info["duration_s"]
        raise RuntimeError(f"render too short: {got:.1f}s of {expected:.0f}s requested")
    store.update_progress(job["id"], "encoding", 0.0)
    dst = config.VIDEO_DIR / f"{job['key']}.mp4"
    encoder = transcode.to_browser_mp4(raw, dst)
    out = transcode.probe(dst)
    if out is None or out["codec"] != "h264":
        raise RuntimeError("transcoded file is not valid H.264")
    render_s = time.time() - (job["started_at"] or time.time())
    store.add_video(job["key"], job["params"], dst.name, "on_demand",
                    simulated_at=time.time(), duration_s=out["duration_s"],
                    render_s=render_s, metrics=result.get("metrics"))
    LOG.info("job %s done: %s (%.0fs video, %s, render %.0fs)",
             job["id"], dst.name, out["duration_s"], encoder, render_s)


def process(job: Dict[str, Any]) -> None:
    LOG.info("job %s start (attempt %s): %s", job["id"], job["attempts"], job["params"])
    if store.get_video(job["key"]) is not None:       # finished meanwhile
        store.finish_job(job["id"], True)
        return
    result = run_render(job)
    try:
        if result.get("event") != "done":
            raise RuntimeError(result.get("error", "unknown render error"))
        finalize(job, result)
        store.finish_job(job["id"], True)
    except Exception as exc:
        msg = str(exc)[:500]
        if job["attempts"] < config.MAX_ATTEMPTS:
            LOG.warning("job %s failed (%s); requeueing", job["id"], msg)
            store.requeue(job["id"], msg)
        else:
            LOG.error("job %s failed for good: %s", job["id"], msg)
            store.finish_job(job["id"], False, msg)
    finally:
        shutil.rmtree(result.get("job_dir", ""), ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config.ensure_dirs()
    store.init()
    n = store.requeue_orphans()
    if n:
        LOG.info("requeued %d job(s) left running by a previous worker", n)
    hb = Heartbeat()
    hb.start()
    store.set_meta(worker_heartbeat=time.time(), carla_online=carla_reachable(),
                   current_job=None)

    # If CARLA (re)starts while we watch, give UE4 time to finish loading the
    # map and compiling shaders: spawning sensors too early segfaults it.
    # A server that is already up when the worker starts is assumed settled.
    up_since: Optional[float] = 0.0 if carla_reachable() else None
    while True:
        if not carla_reachable():
            if up_since is not None:
                LOG.warning("CARLA port %s is down; waiting", config.CARLA_PORT)
            up_since = None
            time.sleep(10)
            continue
        if up_since is None:
            up_since = time.time()
            LOG.info("CARLA is back; settling %.0fs before the next job", config.CARLA_SETTLE_S)
        if time.time() - up_since < config.CARLA_SETTLE_S:
            time.sleep(5)
            continue
        job = store.claim_next()
        if job is None:
            if args.once:
                return 0
            time.sleep(2)
            continue
        hb.current_job = job["id"]
        try:
            process(job)
        finally:
            hb.current_job = None
        if args.once:
            return 0


if __name__ == "__main__":
    sys.exit(main())
