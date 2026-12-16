"""
File: generation/opendrive.py

Purpose:
- The ASAM OpenDRIVE (.xodr) half of a build, the road format RoadRunner
  imports: the flags that make netconvert write it in the same
  run as the SUMO network, what is put right in it afterwards, and reading
  back what the file holds.
- The .xodr is to be the same network as the .net.xml, so a SUMO simulation
  can be watched as it is in 3D. Nothing is put into it that the .net.xml does
  not have.
"""

from __future__ import annotations

import os
import re
import shutil
import xml.etree.ElementTree as ET

from ..shared import ui
from .progress import print_ui, spinner
from .xodr_paths import junction_path_report_lines, redraw_junction_paths


def opendrive_paths(net_path: str) -> dict[str, str]:
    """The .xodr and the unfixed .xodr, named off the network's prefix.

    The same prefix as every other file of the build, so web/server.py's file
    list finds them by the same glob.
    """
    stem = (net_path[: -len(".net.xml")] if net_path.endswith(".net.xml")
            else os.path.splitext(net_path)[0])
    return {"xodr": f"{stem}.xodr", "unfixed": f"{stem}.unfixed.xodr"}


def opendrive_flags(net_path: str) -> list[str]:
    """The flags that make the converting netconvert run write the .xodr beside the .net.xml.

    One run writes both, so they are one network built once. Until 2026-10-26 a
    second run read the finished .net.xml and wrote the .xodr, and that run
    builds the network again, not quite the same: on College Park's major
    roads it moved 222 lane starts and 176 lane ends more than 0.5 m and one
    ramp junction 69 m. The price is that the SUMO network is cut the way
    OpenDRIVE needs, every lane of a road ending at one line across it
    (rectangularLaneCut in the .net.xml). --output.original-names, which gives
    each road its SUMO edge as <userData code="sumoId">, is already one of
    NETCONVERT_BASE_FLAGS, and netconvert refuses an option given twice.
    """
    return [
        "--opendrive-output", opendrive_paths(net_path)["xodr"],
        # Plain roads straight between their shape's points, as SUMO draws
        # them. By default netconvert rounds every bend into a curve: measured
        # on College Park, 1,612 of 4,180 lanes lay more than 0.1 m from their
        # SUMO lane that way, some 4 m, and 219 without. The connecting roads
        # this draws straight too are drawn again from SUMO's internal lanes.
        "--opendrive-output.straight-threshold", "360",
    ]


def finish_opendrive(net_path: str) -> str | None:
    """Put right the .xodr the converting run wrote beside net_path. Return its path, or None.

    Repeated controllers are merged and the geo reference is put right first:
    RoadRunner refuses a file with repeated controllers, and places a file with
    netconvert's geo reference thousands of kilometres away; neither moves a
    road or a lane. The file as it is then, netconvert's own drawing, is kept as
    <prefix>.unfixed.xodr to compare with. Then every junction path is drawn
    again on its SUMO internal lane (xodr_paths.py).

    Until 2026-10-26 SUMOtoRoadRunner also rebuilt merges, raised bridges and
    narrowed lane ends here, in the .xodr alone. Each made the .xodr a
    different network from the .net.xml, so they are gone.
    """
    paths = opendrive_paths(net_path)
    if not os.path.isfile(paths["xodr"]):
        ui.notice("netconvert wrote no OpenDRIVE (.xodr) file. The SUMO network itself was built.")
        return None
    merged = merge_duplicate_controllers(paths["xodr"])
    if merged:
        ui.notice(f"Merged {merged} repeated signal controller(s) in the .xodr: netconvert writes "
                  "a joined traffic light once per junction it covers, and RoadRunner refuses "
                  "a file with a repeated controller id.")
    try:
        if fix_geo_reference(paths["xodr"], net_path):
            ui.notice("Wrote where the network is into the .xodr's geo reference: netconvert gives "
                      "the projection but not the shift the network's x/y were moved by, so RoadRunner "
                      "would put the scene thousands of kilometres off and refuse aerial imagery.")
    except Exception as exc:
        ui.notice(f"The .xodr's geo reference could not be put right ({exc}); RoadRunner may place it elsewhere.")
    shutil.copyfile(paths["xodr"], paths["unfixed"])
    try:
        with spinner("  - Drawing the junction paths as SUMO draws them"):
            summary = redraw_junction_paths(paths["xodr"], net_path)
        print_ui("Junction paths", junction_path_report_lines(summary))
    except Exception as exc:          # the file is only rewritten once all is worked out
        ui.notice(f"The junction paths could not be drawn again ({exc}); they are as netconvert drew them.")
    return paths["xodr"]


def fix_geo_reference(xodr_path: str, net_path: str) -> bool:
    """Write the network's real place on Earth into the .xodr's <geoReference>.

    netconvert moves a network's x/y so they start near 0 - by the netOffset the
    .net.xml records - and the .xodr keeps those x/y, but its geoReference is
    the bare projection: read with it, College Park's centre lands at lat 0.03,
    lon -79.46, 4,323 km off, and RoadRunner sets its World Origin there and
    refuses aerial imagery of the real place as too far away. The fix is the
    same projection with the shift in its false origin (a UTM zone becomes the
    transverse Mercator it is, with x_0 and y_0 moved), which reproduces
    SUMO's own conversion exactly. The x/y themselves are not touched. Returns
    True when the file was changed; a network with no projection or no shift,
    or a projection this does not know, is left alone.
    """
    location = None
    with open(net_path, "rb") as handle:            # <location> comes first: read no further
        for _, element in ET.iterparse(handle, events=("start",)):
            if element.tag == "location":
                location = dict(element.attrib)
                break
            if element.tag in ("edge", "junction"):
                break
    if not location or "netOffset" not in location:
        return False
    off_x, off_y = (float(v) for v in location["netOffset"].split(","))
    proj = _shifted_projection(location.get("projParameter", "!"), off_x, off_y)
    if not proj or (off_x, off_y) == (0.0, 0.0):
        return False
    with open(xodr_path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    found = re.search(r"(<geoReference>\s*<!\[CDATA\[)(.*?)(\]\]>)", text, re.S)
    if not found or found.group(2).strip() == proj:
        return False
    text = text[:found.start(2)] + f"\n {proj}\n" + text[found.end(2):]
    with open(xodr_path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return True


def _shifted_projection(proj: str, off_x: float, off_y: float) -> str | None:
    """A PROJ string whose x/y are proj's plus (off_x, off_y); None for no projection."""
    params: dict[str, str] = {}
    flags: list[str] = []
    for token in proj.split():
        if not token.startswith("+"):
            continue
        if "=" in token:
            key, value = token[1:].split("=", 1)
            params[key] = value
        else:
            flags.append(token[1:])
    if params.get("proj") == "utm":
        zone = int(params.pop("zone"))
        south = "south" in flags
        flags = [flag for flag in flags if flag != "south"]
        params.update({"proj": "tmerc", "lat_0": "0", "lon_0": str(zone * 6 - 183), "k": "0.9996",
                       "x_0": "500000", "y_0": "10000000" if south else "0"})
    elif params.get("proj") in (None, "longlat", "latlong", "lonlat", "latlon"):
        return None
    params["x_0"] = f"{float(params.get('x_0', 0)) + off_x:.2f}"
    params["y_0"] = f"{float(params.get('y_0', 0)) + off_y:.2f}"
    first = [key for key in ("proj", "lat_0", "lon_0", "k", "x_0", "y_0") if key in params]
    return " ".join([f"+{key}={params[key]}" for key in first]
                    + [f"+{key}={value}" for key, value in params.items() if key not in first]
                    + [f"+{flag}" for flag in flags])


def merge_duplicate_controllers(xodr_path: str) -> int:
    """Merge <controller>s that share an id. Return how many copies were merged away.

    A traffic light system that covers several junctions - the "joinedS_..."
    systems --tls.join makes - is written by netconvert once for every junction
    it covers, each time under the same controller id. Measured on College
    Park's major roads: 5 of 49 controllers appeared twice. RoadRunner refuses
    the whole file over it ("Failed to load OpenDRIVE data: Duplicate controller
    ID"), so the copies become one controller that controls every signal any
    copy listed.

    netconvert writes one element per line, and the file is edited line by
    line so nothing but the repeated controllers changes. A file that is not
    laid out that way is left alone.
    """
    with open(xodr_path, encoding="utf-8", newline="") as handle:
        lines = handle.readlines()

    blocks: list[tuple[int, int, str]] = []   # first line, last line, id
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        # A junction names its controllers in self-closing <controller .../>
        # elements, and those are references, not controllers. A controller
        # written on one line is not netconvert's layout and is left as it is.
        if (stripped.startswith("<controller ") and not stripped.endswith("/>")
                and not stripped.endswith("</controller>")):
            ident = _attribute(stripped, "id")
            end = index + 1
            while end < len(lines) and not lines[end].strip().startswith("</controller>"):
                if not lines[end].strip().startswith("<control "):
                    return 0                  # not the layout this was written for
                end += 1
            if end == len(lines) or ident is None:
                return 0
            blocks.append((index, end, ident))
            index = end + 1
            continue
        index += 1

    copies: dict[str, list[tuple[int, int, str]]] = {}
    for block in blocks:
        copies.setdefault(block[2], []).append(block)
    repeated = {ident: found for ident, found in copies.items() if len(found) > 1}
    if not repeated:
        return 0

    replacement: dict[int, list[str]] = {}    # first line of a block -> its new lines
    dropped: set[int] = set()
    for found in repeated.values():
        seen: set[str] = set()
        controls: list[str] = []
        for start, end, _ in found:
            for line in lines[start + 1:end]:
                signal = _attribute(line.strip(), "signalId") or line.strip()
                if signal not in seen:
                    seen.add(signal)
                    controls.append(line)
        first_start, first_end, _ = found[0]
        replacement[first_start] = [lines[first_start], *controls, lines[first_end]]
        for start, end, _ in found[1:]:
            dropped.update(range(start, end + 1))
        dropped.update(range(first_start + 1, first_end + 1))

    out: list[str] = []
    for number, line in enumerate(lines):
        if number in replacement:
            out.extend(replacement[number])
        elif number not in dropped:
            out.append(line)
    with open(xodr_path, "w", encoding="utf-8", newline="") as handle:
        handle.writelines(out)
    return sum(len(found) - 1 for found in repeated.values())


def _attribute(tag: str, name: str) -> str | None:
    """One attribute's value from a single-line XML tag, or None."""
    marker = f' {name}="'
    start = tag.find(marker)
    if start < 0:
        return None
    start += len(marker)
    end = tag.find('"', start)
    return tag[start:end] if end >= 0 else None


def summarize_opendrive(xodr_path: str) -> dict:
    """Count what the .xodr holds: roads, connecting roads, junctions, signals.

    netconvert writes one <road> per SUMO edge, so a two-way street is two
    roads, one for each direction. Roads inside a junction carry its id in
    junction="..."; every other road has junction="-1".
    """
    counts = {
        "version": "",
        "geo_reference": False,
        "roads": 0,
        "connecting_roads": 0,
        "junctions": 0,
        "signals": 0,
        "controllers": 0,
    }
    depth = 0
    for event, element in ET.iterparse(xodr_path, events=("start", "end")):
        if event == "start":
            depth += 1
            continue
        tag = element.tag
        if tag == "header":
            counts["version"] = f"{element.get('revMajor', '')}.{element.get('revMinor', '')}"
        elif tag == "geoReference":
            counts["geo_reference"] = bool((element.text or "").strip())
        elif tag == "signal":
            counts["signals"] += 1
        elif tag == "controller" and depth == 2:
            # Only the top-level ones: a <junction> also names its controllers
            # in child elements of the same tag.
            counts["controllers"] += 1
        elif tag == "road":
            counts["roads"] += 1
            if element.get("junction", "-1") != "-1":
                counts["connecting_roads"] += 1
            element.clear()
        elif tag == "junction":
            counts["junctions"] += 1
            element.clear()
        depth -= 1
    return counts


def opendrive_summary_lines(xodr_path: str, counts: dict) -> list[str]:
    """What the build reports about the .xodr it wrote."""
    plain_roads = counts["roads"] - counts["connecting_roads"]
    return [
        f"  File                      : {xodr_path}",
        f"  OpenDRIVE version         : {counts['version'] or 'unknown'}",
        f"  Roads                     : {plain_roads:,} (one per direction of travel)",
        f"  Junction connecting roads : {counts['connecting_roads']:,}",
        f"  Junctions                 : {counts['junctions']:,}",
        f"  Signals                   : {counts['signals']:,} in {counts['controllers']:,} groups"
        " (positions only; OpenDRIVE has no signal timing)",
        f"  Geo reference             : {'yes' if counts['geo_reference'] else 'no'}",
        "  RoadRunner: OpenDRIVE Viewer Tool, drag it onto the scene, then Build Scene.",
    ]
