"""
File: flow/output.py

Purpose:
- What a turn prints: the User Interface block, a question, a spinner,
  and the Debug Interface block that stays off unless DEBUG is on.
"""

from __future__ import annotations

from ..shared import ui


# Debug Interface output is off: the console shows only user-facing
# information. Set this to True while developing to see the flow summaries.
DEBUG = False

# =========================
# TERMINAL OUTPUT HELPERS
# =========================

def reset_user_interface_block() -> None:
    """Start a fresh User Interface block for the next user input."""
    ui.reset_block()


def print_ui(title: str, lines: list[str] | None = None, detail: bool = False) -> None:
    """Report user-facing information as a section of the current turn."""
    ui.emit_block(title, lines, open_block=True, detail=detail)


def print_question(title: str, lines: list[str] | None = None) -> None:
    """Put a choice to the user.

    The browser UI draws the choice as buttons from the session state, so it
    skips this block rather than showing the question twice. The log keeps the
    numbered list.

    Only the asking is marked this way. "Selected option 2" and "Remaining
    options: 3" are results, and stay ordinary blocks.
    """
    ui.emit_block(title, lines, kind="question", open_block=True)


def print_debug(title: str, lines: list[str] | None = None) -> None:
    """Report debugging information in its own Debug Interface block."""
    if not DEBUG:
        return
    ui.emit_block(title, lines, kind="debug")


def progress_spinner(message: str):
    """Report a long step inside the current User Interface block."""
    return ui.spinner(message, open_block=True)
