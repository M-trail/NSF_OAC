"""
File: generation/build.py

Purpose:
- One build from start to finish: download, pre-check, the network, and
  opening the result in SUMO GUI. Only <prefix>.osm.xml, <prefix>.net.xml and
  <prefix>.xodr are kept in the output folder; everything else is made in a
  work folder under temp/ that is deleted when the build ends. The network is
  made one of two ways:
  - 'roadrunner' (on by default): RoadRunner builds the scene from the OSM and
    writes the .xodr, and the .net.xml is made from that .xodr
    (generation/roadrunner/);
  - without it: netconvert with fixed settings (the SUMO network and its
    OpenDRIVE (.xodr) twin, in one run), then the fixes for 3D (fix_for_3d,
    network_fixes/).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime

from . import overpass
from .osm_precheck import run_osm_precheck
from .progress import print_ui, spinner
from .road_filter import SAFE_HIGHWAYS, ROAD_PROFILES, _make_custom_filter
from ..shared.paths import safe_name, ensure_out_dir, get_sumo_paths
from .netconvert import normalize_netconvert_options, resolve_netconvert_options, run_netconvert
from .network_fixes import fix_network
from .opendrive import finish_opendrive, opendrive_flags, opendrive_summary_lines, summarize_opendrive


# The settings that used to be here were OSMnx's, and every one of them was a
# way of asking it to throw away less: a tag whitelist to widen, an all_oneway
# switch to stop it rewriting one-way roads, a cache to turn on. The source OSM
# now arrives from Overpass unmodified, so there is nothing left to widen. See
# sumotoroadrunner/generation/overpass.py for what changed and what it was measured to
# be worth.

# The two outcomes the caller has to tell apart, because what to do about them
# is opposite: an empty area is answered by editing the request, and a refused
# server is answered by waiting. These names are older than the Overpass client
# and are kept because the tests and the callers below read by them.
OSM_EMPTY_RESPONSE_ERRORS: tuple[type[BaseException], ...] = (overpass.OverpassEmpty,)
OSM_SERVER_ERRORS: tuple[type[BaseException], ...] = (overpass.OverpassError,)

NO_ROADS_FOUND_MESSAGE = (
    "No roads found for this area with the selected road.\n"
    "Either the area has no roads in it, or it has none of the road types you asked for.\n"
    "Try a wider road type (default roads, major roads, local roads, or all roads),\n"
    "or a different area."
)


def road_output_slug(road_label: str | None) -> str:
    """Return a short file-name token for a road subset.

    The road label itself is unusable in a file name: all_roads spells out
    fourteen classes separated by "|", and safe_name() would run them together.
    A preset is named by its key, and an explicit set by its base classes.
    """
    text = (road_label or "").strip()
    if not text:
        return "road"

    for key, spec in ROAD_PROFILES.items():
        if text == spec["label"]:
            return key

    bases: list[str] = []
    for highway in text.split("|"):
        highway = highway.strip()
        if not highway or highway.endswith("_link") or highway in bases:
            continue
        bases.append(highway)
    # Joined with "_" rather than "-": safe_name() keeps only word characters,
    # and a hyphen would be dropped, gluing "motorway|trunk" into "motorwaytrunk".
    return safe_name("_".join(bases))[:40] or "road"


# Windows refuses a longer path unless long paths are switched on, which they
# are not by default - and a file that cannot be written is a picture that is
# silently not there, which is how this was found.
WINDOWS_PATH_LIMIT = 259
# The longest name anything made from one build may take after its prefix: a
# generous allowance, longer than any file this program writes, so that a long
# area name is shortened well before the Windows path limit.
LONGEST_DERIVED_NAME = "_edited_999_twin_99.changed.affected.moved.trips.xml"


def short_area_name(label: str) -> str:
    """The parts of an area's label a file name needs: the place, and where it is.

    Nominatim labels a place with its whole address - "White House, 1600,
    Pennsylvania Avenue Northwest, Ward 2, Washington, District of Columbia,
    20500, United States" - and all of it used to go into the file name, 110
    characters before the road subset and the time. What tells two builds apart
    is the place itself and the state or province it is in, so that is what is
    kept: the first part, and the last part before the country, with house
    numbers and postcodes never counted. A radius stays on the end, places
    joined by " + " are shortened one by one, and a bounding box or a pair of
    coordinates keeps its numbers, since they are all it has.
    """
    text = (label or "").strip()
    if text.startswith("bbox_"):
        return safe_name(text)
    names = []
    for place in text.split(" + "):
        place = place.strip()
        radius = re.search(r"_(\d+m)$", place)
        if radius:
            place = place[: radius.start()]
        parts = [safe_name(part) for part in place.split(",")]
        parts = [part for part in parts if part and not part.replace("_", "").isdigit()]
        if len(parts) >= 2:
            parts = parts[:-1]      # the country
        kept = parts[:1] + [parts[-1]] if len(parts) >= 2 and parts[-1] != parts[0] else parts[:1]
        if not any(character.isalpha() for character in "".join(kept)):
            kept = [safe_name(place)]
        names.append("_".join(part for part in kept + [radius.group(1) if radius else ""] if part))
    return "_".join(name for name in names if name)


def make_output_prefix(name: str, road_label: str | None = None, max_len: int = 140,
                       out_dir: str | None = None) -> str:
    """Name one build by its area, its road subset, and the minute it started.

    The road subset belongs in the name because rebuilding the same area with a
    different subset is the ordinary next request, and the files were otherwise
    indistinguishable. The time is written 2609221015 - 22 September 2026, 10:15.
    Two builds of one area in the same minute used to overwrite each other, which
    is why seconds were once in the name; now the second of them is named ..._2
    instead, and a third ..._3, so the name can be short and nothing is lost.

    Given the folder, the name is also kept short enough that the longest file
    ever made from it (LONGEST_DERIVED_NAME) fits under Windows' path limit
    there. The area is what gives way - never the road subset or the time.
    """
    stamp = datetime.now().strftime("%y%m%d%H%M")
    # A name with no ASCII in it at all still needs a file name.
    area = short_area_name(name) or safe_name(name) or "area"
    limit = max_len
    if out_dir:
        folder = os.path.abspath(out_dir)
        # "_99" is the room a later build in the same minute needs.
        limit = min(limit, WINDOWS_PATH_LIMIT - len(folder) - 1
                    - len(LONGEST_DERIVED_NAME) - len("_99"))
    tail = f"_{road_output_slug(road_label)}_{stamp}"
    area = area[: max(limit - len(tail), 1)].rstrip("_") or "area"
    prefix = f"{area}{tail}"
    if out_dir:
        def taken(candidate: str) -> bool:
            return any(os.path.exists(os.path.join(out_dir, candidate + ending))
                       for ending in (".osm.xml", ".net.xml"))
        if taken(prefix):
            prefix = next((f"{prefix}_{number}" for number in range(2, 100)
                           if not taken(f"{prefix}_{number}")), prefix)
    return prefix


def overpass_cache_dir() -> str:
    """Where downloaded OSM is kept, so re-running a request costs nothing: cache/
    in the project folder, apart from output/.
    """
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(here, "cache")


def build_work_root() -> str:
    """Where builds write what they make on their way, each in a folder of its own that
    is deleted when the build ends: temp/ beside output/.

    Inside the project rather than the system's temp folder, which a packaged app
    can keep to itself where RoadRunner, another program, cannot see it.
    """
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    root = os.path.join(here, "temp")
    os.makedirs(root, exist_ok=True)
    return root


def bbox_clip_options(bbox) -> list[str]:
    """The netconvert arguments that trim a build to the box it asked for.

    Overpass answers with whole ways, so a road that crosses the edge of the box
    arrives entire and would otherwise trail out of the area. This is the same
    boundary the download used and the same boundary OSMnx used to truncate to,
    so the extent of a build is unchanged by the move to Overpass.
    """
    if bbox is None:
        return []
    west, south, east, north = bbox
    return ["--keep-edges.in-geo-boundary",
            f"{west:.7f},{south:.7f},{east:.7f},{north:.7f}"]


def open_in_sumo_gui(sumo_gui: str, net_path: str) -> None:
    subprocess.Popen([sumo_gui, "-n", net_path],
                     # The GUI is the point and still appears. This only stops
                     # the extra console box that would sit behind it.
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def build_sumo_from_area(
    area_spec: dict,
    out_dir: str | None = None,
    simplify: bool = False,
    open_gui: bool = True,
    sumo_home: str | None = None,
    road: str | None = None,
    road_label: str | None = None,
    netconvert_options: list[str] | None = None,
) -> str:
    out_dir = ensure_out_dir(out_dir)
    netconvert_options = normalize_netconvert_options(netconvert_options)

    area_mode = (area_spec.get("area_mode") or "bbox").strip()
    label = (area_spec.get("label") or area_mode).strip()
    polygon = area_spec.get("polygon")
    bbox = area_spec.get("bbox")
    if bbox is None and polygon is not None:
        bbox = polygon.bounds
    if bbox is None:
        raise ValueError("Area spec must contain a bbox or polygon.")

    # `road` is already Overpass QL - _make_custom_filter() writes
    # ["highway"~"^(motorway|...)$"], which is what the query wants verbatim, so
    # no road wording is reinterpreted between the request and the download.
    road_filter = road or _make_custom_filter(SAFE_HIGHWAYS)

    prefix = make_output_prefix(label, road_label, out_dir=out_dir)
    # What a build makes on its way - netconvert's and RoadRunner's working
    # files, the logs - goes to a work folder of its own. Only three files go to
    # the output folder when the build succeeds: the OSM it was built from
    # (<prefix>.osm.xml) and the two files the network is used through,
    # <prefix>.net.xml for SUMO and <prefix>.xodr for 3D. The work folder is
    # deleted however the build ends. Until 2026-11-02 all of it stayed in the
    # output folder, 21 files a build, among which the network was hard to find.
    work_dir = tempfile.mkdtemp(prefix="build_", dir=build_work_root())
    osm_path = os.path.join(work_dir, f"{prefix}.osm.xml")
    # The name has already given way as far as it can. What is left is a folder
    # too deep for Windows, and that is worth saying before a file goes missing.
    deepest = max(len(os.path.join(os.path.abspath(out_dir), prefix)), len(os.path.join(work_dir, prefix)))
    if deepest + len(LONGEST_DERIVED_NAME) > WINDOWS_PATH_LIMIT:
        print_ui("Message", [
            "SUMOtoRoadRunner's folder is deep, so some files of this build can pass Windows'",
            "260-character path limit and not be written.",
            "Moving SUMOtoRoadRunner to a folder with a shorter path, such as C:\\SUMOtoRoadRunner, avoids it.",
        ])

    scene = None
    xodr_path = None
    try:
        # Downloading and saving used to be two steps because OSMnx built a graph in
        # between. There is no graph now: what the server sends is what the file
        # holds, so there is one step and it is honestly named.
        with spinner("  - Downloading road network"):
            try:
                fetch = overpass.fetch_osm(bbox, road_filter, osm_path,
                                           cache_dir=overpass_cache_dir())
            except OSM_EMPTY_RESPONSE_ERRORS as exc:
                # An area with none of the asked-for roads in it. Left alone this
                # reaches netconvert as "Error: No nodes loaded", which reads as a
                # broken tool rather than as an answerable request.
                raise RuntimeError(NO_ROADS_FOUND_MESSAGE) from exc
            except OSM_SERVER_ERRORS as exc:
                # A refused or failed download is not the request being wrong, and
                # the thing to do about it is different: wait, not edit. The client
                # has already written the sentence that says which.
                raise RuntimeError(str(exc)) from exc

        print_ui("Road network download", fetch.report_lines(), detail=True)

        # The read-only pre-check runs before every conversion. It reports potential
        # source OSM problems without modifying the OSM file or blocking SUMO
        # generation, and its summary is shown to the user below.
        try:
            with spinner("  - Checking basic OSM structure and tags"):
                osm_precheck_report = run_osm_precheck(
                    osm_path=osm_path,
                    output_dir=work_dir,
                    output_prefix=prefix,
                    write_issues_csv=False,
                )
            precheck_summary = osm_precheck_report.get("summary", {})
            precheck_counts = osm_precheck_report.get("issue_counts", {})
            precheck_connectivity = osm_precheck_report.get("connectivity", {})

            precheck_lines = [
                f"  Status                    : {precheck_summary.get('status', 'unknown')}",
                f"  Review items              : {precheck_summary.get('review_item_count', 0)}",
                f"  Affected OSM elements     : {precheck_summary.get('affected_element_count', 0)}",
                f"  Main component ratio      : {precheck_connectivity.get('largest_connected_component_ratio_percent', 0.0):.2f}%",
                f"  Disconnected components   : {precheck_connectivity.get('number_of_disconnected_components', 0)}",
            ]
            if precheck_counts:
                precheck_lines.extend([
                    "  Items requiring review:",
                    *[f"    {issue_type}: {count}" for issue_type, count in precheck_counts.items()],
                    "  The original OSM data was not modified.",
                    "  SUMO conversion will continue.",
                ])
            else:
                precheck_lines.append("  No structural or tag review items were detected.")
            print_ui("OSM pre-check", precheck_lines)
        except Exception as exc:
            # A reporting failure should not replace netconvert as the build gate.
            print_ui("OSM pre-check", [
                f"  Pre-check could not be completed: {exc}",
                "  SUMO conversion will still be attempted.",
            ])

        net_path = os.path.join(work_dir, f"{prefix}.net.xml")

        with spinner("  - Preparing netconvert command"):
            netconvert, sumo_gui = get_sumo_paths(sumo_home=sumo_home)

        with spinner("  - Applying SUMO conversion options"):
            # The full option list is shown once in the final completion summary.
            time.sleep(0.2)

        if "roadrunner" in resolve_netconvert_options(netconvert_options):
            # RoadRunner builds the scene from the OSM and writes the .xodr; the
            # .net.xml is made from that .xodr and the OSM's traffic information is
            # put back on it (generation/roadrunner/). The OSM is cut to the area
            # first, as netconvert would cut it below. Unlike fix_for_3d, a failure
            # here stops the build: there is no network without it. Imported here,
            # as fix_for_3d imports its steps, so a missing numpy, shapely or pyproj
            # stops only this way of building.
            try:
                from .roadrunner import build_with_roadrunner
                from .roadrunner.pipeline import opendrive_lines as rr_opendrive_lines
                built = build_with_roadrunner(osm_path, bbox, net_path, netconvert)
            except (ImportError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"The RoadRunner build stopped: {exc}\nSwitching off the 'roadrunner' "
                                   "characteristic builds with netconvert alone.") from exc
            xodr_path, scene = built["xodr"], built["scene"]
        else:
            # Clipping is netconvert's job now. Overpass answers with whole ways, so a
            # road crossing the edge of the area arrives entire - measured on College
            # Park, 7.4% of the nodes landed outside the box, the furthest 1.07 km out.
            # OSMnx used to trim that itself, to the bounding box, and the same box is
            # what is trimmed to here: the area a build covers is not changing, only
            # what is inside it.
            # The same run writes the network as OpenDRIVE, for RoadRunner:
            # one network built once, written in two formats (see opendrive_flags).
            run_netconvert(osm_path, net_path, netconvert, netconvert_options,
                           extra_flags=bbox_clip_options(bbox) + opendrive_flags(net_path))

            # What lies wrong in 3D - ramps drawn on their road, junctions a few metres
            # apart, flat bridges and tunnels, lanes ending with nowhere to go - is put right in the
            # network itself: a copy of the OSM and netconvert's own node, edge and
            # connection files, converted again in one run, so the .xodr stays the
            # .net.xml's twin. The OSM as downloaded is left as it is. Like the .xodr,
            # this never stops a build: when a step fails, the network is the one above.
            # It runs on every build made this way (a characteristic until 2026-11-02).
            fix_network(osm_path, net_path, netconvert, netconvert_options, bbox_clip_options(bbox))

            # What is put right in the .xodr afterwards changes no road and adds
            # nothing the .net.xml does not have; the junction paths are drawn again
            # on SUMO's internal lanes. None of it can stop a build.
            xodr_path = finish_opendrive(net_path)

        # The OSM the network was built from and the two files it is used
        # through go to the output folder; the rest goes with the work folder.
        kept = os.path.join(out_dir, f"{prefix}.osm.xml")
        shutil.move(osm_path, kept)
        osm_path = kept
        kept = os.path.join(out_dir, f"{prefix}.net.xml")
        shutil.move(net_path, kept)
        net_path = kept
        if xodr_path:
            kept = os.path.join(out_dir, f"{prefix}.xodr")
            shutil.move(xodr_path, kept)
            xodr_path = kept
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    if xodr_path:
        title = "OpenDRIVE (.xodr) from RoadRunner" if scene else "OpenDRIVE (.xodr)"
        try:
            with spinner("  - Reading the OpenDRIVE file back"):
                xodr_counts = summarize_opendrive(xodr_path)
            print_ui(title, rr_opendrive_lines(xodr_path, xodr_counts, scene) if scene
                     else opendrive_summary_lines(xodr_path, xodr_counts))
        except Exception as exc:
            print_ui(title, [f"  Written to {xodr_path}, but it could not be read back: {exc}"])

    print_ui("Output files", [
        f"  OSM XML               : {osm_path}",
        f"  SUMO net XML          : {net_path}",
        f"  OpenDRIVE XODR        : {xodr_path or '<not created>'}",
        *([f"  RoadRunner scene      : {scene}, in the RoadRunner project"] if scene else []),
        "  Nothing else is kept: what the build made on its way went with its work folder.",
    ], detail=True)

    if open_gui:
        open_in_sumo_gui(sumo_gui, net_path)

    return net_path
