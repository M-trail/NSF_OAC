"""
File: shared/ui.py

Purpose:
- Owns where a turn's output goes.

Flow:
- The flow and the build steps describe what happened by emitting blocks, notices,
  and progress steps. They do not decide where it is shown.
- TerminalSink prints to the console (under pythonw, the log file): one
  "[User Interface]" header per turn, titled sections under it, and a spinner
  for every long step.
- CollectingSink records the same events as data instead, so the browser UI can
  render a turn. An on_event callback makes the recording live, which is what
  lets a build report progress while it is still running.

Main Functions:
- use_sink(): run a block of work with a different destination.
- emit_block(detail=True): reference material rather than a result. The
  console prints it like anything else; the page folds it.
- emit_block(kind="question"): a choice being put to the user. The console
  prints the numbered list; the page draws the same choice as buttons from the
  session state and skips this block, so the question is not shown twice.
- emit_block(), notice(), spinner(): what the rest of the package calls.
- reset_block(): start a fresh User Interface block for the next turn.

Notes:
- Only the destination lives here. Nothing in this file decides what to say.
"""

from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

PURPLE = "\033[95m"
RESET = "\033[0m"

SPINNER_FRAMES = ["\\", "|", "/", "-"]
SPINNER_INTERVAL = 0.15


class Step:
    """A running step, for anything slow enough to have to say how far it got.

    `with ui.spinner(...) as step: step.note("37%")`. A step that says nothing
    is what every step used to be and still costs nothing; a step that reads an
    851 MB network for 51 seconds says "Reading the network 37%" instead of
    looking stuck.
    """

    def __init__(self, say: Callable[[str], None]) -> None:
        self._say = say

    def note(self, text: str) -> None:
        self._say(str(text))


class TerminalSink:
    """The console output this tool has always produced."""

    interactive = True

    def __init__(self) -> None:
        self._block_open = False

    def reset_block(self) -> None:
        self._block_open = False

    def _open_block(self) -> None:
        if not self._block_open:
            print(f"\n{PURPLE}[User Interface]{RESET}")
            self._block_open = True

    def block(self, title: str, lines: list[str], kind: str = "ui",
              open_block: bool = False, detail: bool = False) -> None:
        if kind == "debug":
            if self._block_open:
                print()
                self._block_open = False
            print(f"{PURPLE}[Debug Interface]{RESET}")
            if title:
                print(f"\n{title}")
            for line in lines:
                print(line)
            print()
            return

        if open_block:
            self._open_block()
        print(f"\n{title}")
        for line in lines:
            print(line)

    def notice(self, text: str) -> None:
        print(text)

    @contextmanager
    def spinner(self, message: str, open_block: bool = False):
        if open_block:
            self._open_block()
        stop = threading.Event()
        # What the step is saying about itself, and the longest line written so
        # far: a note that shrinks would otherwise leave the old one's tail on
        # the line, because this rewrites one line rather than printing lines.
        said = {"note": "", "width": 0}

        def run() -> None:
            i = 0
            while not stop.is_set():
                note = f" {said['note']}" if said["note"] else ""
                line = f"{message}{note} {SPINNER_FRAMES[i % len(SPINNER_FRAMES)]}"
                said["width"] = max(said["width"], len(line))
                sys.stdout.write("\r" + line.ljust(said["width"]))
                sys.stdout.flush()
                i += 1
                time.sleep(SPINNER_INTERVAL)
            sys.stdout.write("\r" + f"{message} done.".ljust(said["width"]) + "   \n")
            sys.stdout.flush()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield Step(lambda text: said.__setitem__("note", text))
        finally:
            stop.set()
            thread.join()


class CollectingSink:
    """Record the same events as data, optionally reporting them as they happen."""

    interactive = False

    def __init__(self, on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.events: list[dict[str, Any]] = []
        self.on_event = on_event

    def _push(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:
                # A front end that has gone away must not break the build.
                pass

    def reset_block(self) -> None:
        self.events = []

    def block(self, title: str, lines: list[str], kind: str = "ui",
              open_block: bool = False, detail: bool = False) -> None:
        self._push({"type": "block", "kind": kind, "title": title,
                    "lines": list(lines), "detail": bool(detail)})

    def notice(self, text: str) -> None:
        self._push({"type": "notice", "text": text.strip()})

    @contextmanager
    def spinner(self, message: str, open_block: bool = False):
        step = message.strip().lstrip("- ").strip()
        self._push({"type": "progress", "step": step, "state": "start"})
        try:
            yield Step(lambda text: self._push(
                {"type": "progress", "step": step, "state": "note", "note": text}))
        finally:
            self._push({"type": "progress", "step": step, "state": "done"})


# Where output goes when the thread emitting it has not said otherwise: a
# terminal, or under pythonw the log file.
_default_sink: Any = TerminalSink()

# And where it goes when it has. Per thread, not per process.
#
# This used to be one module global that use_sink() swapped and swapped back.
# It works for the CLI, which is one thread doing one thing, and it is wrong for
# the web server, which is a ThreadingHTTPServer: /api/twin/intervene is
# deliberately lock-free - the moment worth changing something at is usually a
# moment when something else is running - so a change applied from one window
# emitted through whatever sink a turn in ANOTHER window had installed, and its
# "Saving the moment at 300s" was written into that turn's response stream,
# addressed to somebody who had not asked for it. With no turn running it went
# the other way, to the log file, where the page could not see it at all.
#
# operation/runner.py has a rule in its header saying nothing there may call ui at
# all, for exactly this reason. The rule stays - a stepping thread has better
# things to do than format prose - but it is now a choice rather than the only
# thing standing between the twin and somebody else's transcript.
_per_thread = threading.local()


def get_sink() -> Any:
    return getattr(_per_thread, "sink", None) or _default_sink


@contextmanager
def use_sink(sink: Any):
    """Send everything emitted inside this block, ON THIS THREAD, elsewhere.

    Restored to whatever it was rather than to None, so nesting works: a build
    inside a build goes back to the outer one's sink and not to the terminal.
    """
    previous = getattr(_per_thread, "sink", None)
    _per_thread.sink = sink
    try:
        yield sink
    finally:
        _per_thread.sink = previous


def reset_block() -> None:
    get_sink().reset_block()


def emit_block(title: str, lines: list[str] | None = None, kind: str = "ui",
               open_block: bool = False, detail: bool = False) -> None:
    get_sink().block(title, list(lines or []), kind=kind, open_block=open_block, detail=detail)


def notice(text: str) -> None:
    """One loose line that is not part of a titled section."""
    get_sink().notice(text)


def spinner(message: str, open_block: bool = False):
    return get_sink().spinner(message, open_block=open_block)
