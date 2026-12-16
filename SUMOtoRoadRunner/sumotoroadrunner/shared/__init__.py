"""
File: shared/__init__.py

Purpose:
- What every part uses. Nothing here imports from the other packages.

Modules:
- state.py:        SessionState, the one object a session keeps between turns.
- ui.py:           where a turn's output goes: the console (or log file), or collected for the browser.
- memory.py:       short-term session memory, cleared at startup and exit.
- environment.py:  Python package and SUMO checks, run at startup.
- paths.py:        the project folder, output/, safe file names, and SUMO's programs.
"""
