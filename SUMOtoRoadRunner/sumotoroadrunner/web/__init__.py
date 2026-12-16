"""
File: web/__init__.py

The browser front end for SUMOtoRoadRunner.

- server.py serves the page and runs each turn through flow/turns.py
  (run_selection_turn for the form, run_choice_turn for an answer to a question),
  and each simulation through simulation/pipeline.py.
- static/index.html is the page itself, with its stylesheet in static/style.css
  and its script in static/app.js - no external assets.

Run it with SUMOtoRoadRunner.bat, or with `python -m sumotoroadrunner.web`.
"""

from .server import serve

__all__ = ["serve"]
