"""
File: generation/progress.py

Purpose:
- How a build step is reported: a section of the current turn, or a
  spinner while it runs. Where it goes is ui.py's decision.
"""

from __future__ import annotations

from ..shared import ui


def print_ui(title: str, lines: list[str] | None = None, detail: bool = False) -> None:
    """Report a network step as a section of the current turn."""
    ui.emit_block(title, lines, detail=detail)


def spinner(message: str):
    """Report a long blocking step while it runs."""
    return ui.spinner(message)
