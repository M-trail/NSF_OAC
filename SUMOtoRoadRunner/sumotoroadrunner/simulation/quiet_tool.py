"""
File: simulation/quiet_tool.py

Purpose:
- Runs one of SUMO's own tools/*.py scripts without letting anything it starts
  put a console window on the screen.

Why this exists
---------------
Under the browser UI the server runs from pythonw.exe, which has no console of
its own. On Windows a console program started by a process with no console gets
a new one, and on Windows 11 that arrives as a Windows Terminal window: it
flashes up, takes focus, and disappears. Passing CREATE_NO_WINDOW fixes that for
a process started here.

randomTrips.py is not started here all the way down. It is SUMO's script, and
with --validate it runs duarouter with a bare subprocess.call(). No flag on
randomTrips reaches that, and a person who closes the window that flashes up
kills the traffic generation halfway through.

What does reach it is the interpreter: subprocess.call and subprocess.run both go
through subprocess.Popen, and the script imports subprocess from the interpreter
this file runs in. Replacing Popen before handing over covers every process the
script starts. The script still runs as its own process, so its exit code and
its stderr arrive unchanged.

Usage:
    python <path to this file> <script.py> [args...]
"""
from __future__ import annotations

import runpy
import subprocess
import sys

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_Popen = subprocess.Popen


class _QuietPopen(_Popen):
    """subprocess.Popen, with the no-window flag added to every call."""

    def __init__(self, *args, **kwargs):
        if CREATE_NO_WINDOW:
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_NO_WINDOW
        super().__init__(*args, **kwargs)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv if argv is None else argv)
    if len(argv) < 2:
        print("usage: python quiet_tool.py <script.py> [args...]", file=sys.stderr)
        raise SystemExit(2)
    subprocess.Popen = _QuietPopen
    sys.argv = argv[1:]
    runpy.run_path(argv[1], run_name="__main__")


if __name__ == "__main__":
    main()
