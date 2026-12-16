"""
File: setup_spinner.py

Purpose:
- Shows a small console spinner while the launcher's setup commands run.

Flow:
- SUMOtoRoadRunner_Web.bat calls this file with a message and a command.
- This file runs the command quietly.
- While the command is running, it shows a rotating spinner.
- It exits with the same return code as the command.

Main Functions:
- run_with_spinner(): runs one setup command with spinner feedback.
- main(): reads command-line arguments and starts the spinner.

Notes:
- This file is only used during setup.
- It does not affect the main SUMOtoRoadRunner workflow.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time


def run_with_spinner(message: str, cmd: list[str]) -> int:
    stop = threading.Event()
    frames = ["\\", "|", "/", "-"]

    def animate() -> None:
        i = 0
        while not stop.is_set():
            sys.stdout.write(f"\r[INFO] {message} {frames[i % len(frames)]}")
            sys.stdout.flush()
            i += 1
            time.sleep(0.15)

    thread = threading.Thread(target=animate, daemon=True)
    thread.start()
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        stop.set()
        thread.join()

    if proc.returncode == 0:
        sys.stdout.write(f"\r[OK] {message} done.   \n")
    else:
        sys.stdout.write(f"\r[ERROR] {message} failed.   \n")
    sys.stdout.flush()
    return proc.returncode


def main() -> int:
    if "--" not in sys.argv or len(sys.argv) < 4:
        print("Usage: setup_spinner.py <message> -- <command> [args...]")
        return 2

    sep = sys.argv.index("--")
    message = " ".join(sys.argv[1:sep]).strip()
    cmd = sys.argv[sep + 1:]
    if not message or not cmd:
        print("Usage: setup_spinner.py <message> -- <command> [args...]")
        return 2

    return run_with_spinner(message, cmd)


if __name__ == "__main__":
    raise SystemExit(main())
