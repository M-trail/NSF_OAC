"""
File: generation/__init__.py

Purpose:
- Turns a settled area and road selection into a SUMO network and a matching
  OpenDRIVE (.xodr) file.

Modules:
- geocoding.py:    Nominatim search, and which candidates are places.
- area.py:         a bbox or radius typed as text, the area spec of a place or
                   several, and the area size guard.
- road_filter.py:  road presets, OSM highway classes, and the Overpass filter.
- build.py:        build_sumo_from_area(): one build from start to finish.
- overpass.py:     downloads the road network, as raw OSM.
- osm_precheck.py: read-only review of that OSM, run before netconvert.
- netconvert.py:   the conversion characteristic and running netconvert.
- roadrunner/:     the 'roadrunner' characteristic, on by default: RoadRunner builds the scene
                   from the OSM and writes the .xodr, and the .net.xml is made from that .xodr
                   with the OSM's traffic information put back (see roadrunner/pipeline.py).
- opendrive.py:    with 'roadrunner' off, the network as OpenDRIVE (.xodr), written by the
                   same netconvert run, and what is put right in it afterwards.
- xodr_paths.py:   the .xodr's junction paths drawn on SUMO's internal lanes, so the
                   .xodr is the same network as the .net.xml.
- network_fixes/:  fix_for_3d - what lies wrong in 3D put right in the network itself,
                   a copy of the OSM and netconvert's own files, converted again in one
                   run (see network_fixes/pipeline.py).
- progress.py:     how a build step reports itself.
Where output/ is and where SUMO's programs are: shared/paths.py.

Flow:
- The flow (sumotoroadrunner/flow/) calls the location helpers to search places
  and build area specs, and the road helpers to turn the selected road classes
  into an OSM highway filter.
- build_sumo_from_area() receives the final area and road selection.
- overpass.py downloads the road network, as raw OSM, saved as .osm.xml.
- With 'roadrunner' on (the default), RoadRunner builds the scene from the OSM cut
  to the area and exports it as OpenDRIVE (.xodr); netconvert makes the .net.xml
  from that .xodr, and the steps below do not run.
- Otherwise SUMO netconvert creates the .net.xml, and in the same run the same
  network as OpenDRIVE (.xodr), whose junction paths are then drawn on SUMO's
  internal lanes. netconvert's settings are fixed.
- fix_for_3d then converts the network again with lane counts, ramps, close
  junctions, carriageways, bridge and tunnel heights, lane ends and turn
  restrictions put right in a copy of the OSM and in netconvert's node, edge and
  connection files.
- netconvert joins junctions and guesses ramps, roundabouts and signals, and removes
  geometry points, so the network is built to be simulated rather than to be a
  faithful transcript of the saved .osm.xml. Signals run actuated.
- No traffic light is invented at a junction OSM says nothing about: --tls.guess
  stays at netconvert's own default of false.
- A build keeps three files in output/: the OSM it was built from (.osm.xml),
  the SUMO network (.net.xml) and its OpenDRIVE twin (.xodr). Everything else -
  the pre-check JSON, netconvert's and RoadRunner's working files, the logs - is
  made in a work folder under temp/ and deleted when the build ends.
- netconvert runs twice: once to convert, once to save the .netccfg. It does one or
  the other - given --save-configuration it writes the config and exits without
  converting, and without even opening the input.

Main Function Groups:
- Path/file helpers: safe_name(), get_project_root(), ensure_out_dir() in shared/paths.py;
  road_output_slug(), make_output_prefix() in build.py.
- Bbox/radius parsers (area.py): parse_bbox_text(), parse_lat_lon_text(), parse_radius_to_meters().
- Location helpers (geocoding.py): nominatim_search(), filter_place_options(), filter_center_options().
- Area builders (area.py): make_place_area_spec(), make_bbox_area_spec(), make_point_radius_area_spec(), make_multi_place_area_spec().
- SUMO helpers: get_sumo_paths() in shared/paths.py; get_sumo_option_summary_lines(), run_netconvert()
  in netconvert.py; open_in_sumo_gui(), build_sumo_from_area() in build.py.
- Conversion characteristics (netconvert.py): NETCONVERT_TOGGLES, NETCONVERT_DEFAULT_OPTIONS,
  normalize_netconvert_options(), resolve_netconvert_options(), netconvert_sidecar_paths().
- Road helpers (road_filter.py): resolve_road_request(), format_road_options().

Notes:
- User interaction stays in sumotoroadrunner/flow/ and the web page.
- Where output goes is ui.py's decision, not this package's.
"""
