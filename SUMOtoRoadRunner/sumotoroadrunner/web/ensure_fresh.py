"""
File: web/ensure_fresh.py

Purpose:
- Decides whether a server already listening on the port is worth keeping.

Why this exists
---------------
The server is started with pythonw.exe, so it has no window. If the launcher
simply opened the page whenever something was listening on the port, a person
re-running it after the code was changed would see the page they expected and be
served by a process that had imported the old modules, with nothing on screen to
say so.

So the launcher asks here first. A server running the code that is on disk is
kept - re-running the launcher should not throw away the page somebody is using.
A server older than the files is asked to quit, and this waits for the port. So
is a server running from a different copy of the SUMOtoRoadRunner folder, which
has no newer files of its own to notice.

Main Functions:
- main(): exit 0 to keep what is running, 1 to start a new one.

Notes:
- Standard library only, and it must not import the rest of the package: it runs
  before the environment check and its job is to be able to run at all.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# How long to wait for a server that has been asked to quit to let go of the
# port. A build in progress finishes first.
GIVE_UP_AFTER_S = 20.0

# The same default the server uses (web/server.py DEFAULT_PORT). Not imported:
# this file must not import the rest of the package.
DEFAULT_PORT = 8766


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def _ask(host: str, port: int, path: str, post: bool = False) -> dict:
    request = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=b"{}" if post else None,
        headers={"Content-Type": "application/json"},
        method="POST" if post else "GET")
    with urllib.request.urlopen(request, timeout=5) as answer:
        return json.loads(answer.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Keep a running SUMOtoRoadRunner server, or clear the way for a new one.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    if not _listening(args.host, args.port):
        return 1  # nothing there; start one

    try:
        news = _ask(args.host, args.port, "/api/freshness")
    except (urllib.error.URLError, OSError, ValueError):
        # Something is on the port and it is not answering as SUMOtoRoadRunner.
        # Starting a second one would fail to bind, so say so rather than looping.
        print(f"[!] Something is already using port {args.port} and it is not "
              f"SUMOtoRoadRunner. Close it, or start SUMOtoRoadRunner on another port.")
        return 2

    # The same question across copies of the folder. A release is made by copying
    # it, and a server still running from the previous copy has nothing newer on
    # its own disk, so it answered "not stale" and the new copy's launcher kept
    # it. A server too old to say where it runs from is treated as elsewhere.
    here = os.path.normcase(str(Path(__file__).resolve().parents[2]))
    there = news.get("project_root")
    elsewhere = not there or os.path.normcase(str(there)) != here

    if not elsewhere and not news.get("server_is_stale"):
        return 0  # it is running the code on disk; keep it

    if elsewhere:
        print(f"[!] The server on port {args.port} is running from another folder"
              + (f" ({there})." if there else "."))
    else:
        newest = news.get("newest_file") or "the code"
        print(f"[!] The server that is running started before {newest} was saved, so "
              f"it is running the old version.")
    print("    Stopping it and starting a fresh one.")
    try:
        _ask(args.host, args.port, "/api/quit", post=True)
    except (urllib.error.URLError, OSError, ValueError):
        pass

    waited = 0.0
    while waited < GIVE_UP_AFTER_S:
        if not _listening(args.host, args.port):
            return 1
        time.sleep(0.5)
        waited += 0.5

    print(f"[!] It did not let go of port {args.port} within "
          f"{GIVE_UP_AFTER_S:.0f} seconds. Close it from Task Manager "
          f"(pythonw.exe) and run this again.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
