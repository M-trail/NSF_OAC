"""
File: web/__main__.py

Entry point for the browser UI: python -m sumotoroadrunner.web

SUMOtoRoadRunner.bat starts this with pythonw.exe so no console window is left
behind for the user to keep open, which means nothing has anywhere to print.
--log gives it somewhere: the same lines a console would have shown, in a file.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .server import DEFAULT_PORT, serve


def _redirect_output(log_path: str) -> None:
    """Send print() to a file. Under pythonw there is no console to send it to."""
    path = Path(log_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
    except OSError:
        return
    sys.stdout = stream
    sys.stderr = stream


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the SUMOtoRoadRunner browser UI.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Interface to bind. Local by default; this is not a service.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window.")
    parser.add_argument("--log", default="",
                        help="Write everything that would have been printed to this file.")
    args = parser.parse_args()

    if args.log or sys.stdout is None:
        _redirect_output(args.log or "temp/sumotoroadrunner_web.log")

    serve(host=args.host, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
