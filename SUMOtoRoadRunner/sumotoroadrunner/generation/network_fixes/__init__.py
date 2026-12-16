"""
File: generation/network_fixes/__init__.py

Purpose:
- The fix_for_3d characteristic: fixes made to the SUMO network itself - a
  copy of the OSM and netconvert's own node, edge and connection files - so
  the .net.xml and the .xodr written with it in one run stay one network.
  pipeline.fix_network runs the steps in order.
"""

from .pipeline import fix_network, fixed_input_paths

__all__ = ["fix_network", "fixed_input_paths"]
