"""
File: __init__.py

SUMOtoRoadRunner: a SUMO network and a matching OpenDRIVE (.xodr) file from
OpenStreetMap, with RoadRunner building the roads, and a SUMO run replayed in
RoadRunner beside the 2D view.

Package layout:
- setup_spinner.py: progress display for the launcher
- flow/:            from a filled-in form to a build: the area, the questions, the build
- generation/:      building a network: places and areas, road subsets, the OSM
                    download, RoadRunner and netconvert, the OpenDRIVE copy
- simulation/:      running a built network in SUMO and filming it in RoadRunner
- shared/:          session state, output routing, memory, environment checks, paths
- web/:             the browser front end

Each folder's __init__.py lists its modules and what each one is for.
"""

__all__ = []
