"""
File: generation/roadrunner/__init__.py

Purpose:
- The 'roadrunner' characteristic (on by default since 2026-11-01): RoadRunner
  builds the scene from the downloaded OSM and exports it as OpenDRIVE, and the
  SUMO network is made from that .xodr, with OSM's names, speeds, signals and
  turn restrictions put back. Without it, netconvert converts the OSM and writes
  both files in one run, as before (netconvert.py, network_fixes/, opendrive.py).

Modules:
- api.py:        RoadRunner through CmdRoadRunnerApi.exe; the scene built from the OSM, saved and exported.
- osm_clip.py:   the OSM cut to the area, since RoadRunner imports whatever the file holds.
- xodr_lanes.py: OpenDRIVE lanes as sampled centre lines.
- fold.py:       roads under 1 m between junctions folded into the junction.
- convert.py:    the .xodr as a SUMO network: outlines, lane shapes, joints, connections, netconvert.
- osm_info.py:   OSM's traffic information as netconvert patch files.
- pipeline.py:   the build from the OSM to the .xodr and the .net.xml.

Needs RoadRunner (R2026b was used) and a logged-in Windows session while it runs, plus numpy, shapely and
pyproj. The development checks behind it are in rr_osm_2610311 and rr_osm_replay_2611011.
"""

from .api import RoadRunnerError
from .pipeline import build_with_roadrunner

__all__ = ["RoadRunnerError", "build_with_roadrunner"]
