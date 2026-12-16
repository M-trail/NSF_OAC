"""
File: generation/roadrunner/pipeline.py

Purpose:
- The 'roadrunner' characteristic's build, from the downloaded OSM to the
  .xodr and the .net.xml. build.py calls it in place of netconvert's OSM
  conversion and fix_for_3d:
  1. the OSM cut to the area (osm_clip.py) -> <prefix>.clip.osm;
  2. RoadRunner builds a scene from it (api.py), in a new scene, saved in the RoadRunner project as <prefix> and
     exported as <prefix>.xodr;
  3. lanes of two roads kept off each other in <prefix>.xodr (apart.py), the OSM left as it is: lanes moved
     aside, and short roads still squeezed between junctions folded into them; then the merges RoadRunner draws
     as a pinch are joined (merges.py);
  4. heights steeper than a road can be smoothed in <prefix>.xodr (grades.py);
  5. roads under 1 m folded into their junctions (fold.py) -> <prefix>.folded.xodr, which netconvert reads (with
     no signals in it);
  6. junction outlines (<prefix>.shapes.nod.xml) and netconvert's first run, which tells which SUMO lane each
     .xodr lane became;
  7. lane shapes (<prefix>.lanes.edg.xml), outlines where roads meet without a junction
     (<prefix>.joints.nod.xml), the junction connections (<prefix>.connections.con.xml), and netconvert again:
     the network without OSM information;
  8. OSM information put back on it (osm_info.py) -> <prefix>.osminfo.edg.xml, .nod.xml, .con.xml, .json;
  9. netconvert a third time with all of it -> <prefix>.net.xml (and <prefix>.netccfg);
  10. SUMO's traffic lights put into <prefix>.xodr as signals (signals.py). When step 3, 4 or 10 changed
     <prefix>.xodr, RoadRunner reads it back and saves that as the scene <prefix>, so the scene shows what the
     .xodr and SUMO have.
The networks of steps 6 and 7 are deleted when the build is done. build.py runs all of it in a work folder
and keeps only the OSM, <prefix>.net.xml and <prefix>.xodr (since 2026-11-02); RoadRunner's scene stays in
its project. Since 2026-11-05 every build works in a new RoadRunner: any RoadRunner running is closed first
(api.fresh_start), and the build's own is closed when the build is done, also when a step fails.

Development checks, 2026-11-01 (rr_osm_2610311, rr_osm_replay_2611011): College Park's
.net.xml made this way lies on RoadRunner's .xodr (road lane points 99.98 % within 5 cm, junction paths
99.5 %), and SUMO runs replayed in RoadRunner keep their positions within 1.2 cm.
"""

from __future__ import annotations

import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from ..progress import print_ui, spinner
from . import api, apart, grades, merges, signals
from .convert import (connection_patch, joint_shapes, junction_shapes, lane_shapes, run_netconvert,
                      write_lane_shapes, write_node_shapes)
from .fold import fold
from .osm_clip import clip_osm
from .osm_info import osm_patches


def build_paths(net_path: str) -> dict[str, str]:
    stem = net_path[: -len(".net.xml")] if net_path.endswith(".net.xml") else os.path.splitext(net_path)[0]
    return {
        # RoadRunner takes an OSM file only by the extension .osm ("File extension 'xml' is not valid for
        # format 'OpenStreetMap'"), so this one is not <prefix>.something.osm.xml like the download.
        "clip": f"{stem}.clip.osm",
        "xodr": f"{stem}.xodr",
        "shifted": f"{stem}.shifted.xodr",
        "folded": f"{stem}.folded.xodr",
        "shapes": f"{stem}.shapes.nod.xml",
        "pass1": f"{stem}.pass1.net.xml",
        "lanes": f"{stem}.lanes.edg.xml",
        "joints": f"{stem}.joints.nod.xml",
        "connections": f"{stem}.connections.con.xml",
        "plain": f"{stem}.plain.net.xml",
        "osminfo": f"{stem}.osminfo",
        "config": f"{stem}.netccfg",
    }


def typemap_for(netconvert: str) -> str:
    """SUMO's OSM type map, which netconvert's OSM import uses by default: road class -> priority, speed."""
    return str(Path(netconvert).resolve().parents[1] / "data" / "typemap" / "osmNetconvert.typ.xml")


def lanes_against_their_side(xodr: str) -> int:
    """Lanes RoadRunner marks as driven against their side (userData travelDir). netconvert reads a lane's side
    only, so it would run such a lane the wrong way. RoadRunner writes them when it exports a scene it had
    read from OpenDRIVE; an export straight from its OSM import has none (College Park: 0)."""
    n = 0
    for lane in ET.parse(xodr).getroot().iter("lane"):
        vector = lane.find("userData/vectorLane")
        travel = vector.get("travelDir") if vector is not None else None
        lid = int(lane.get("id", "0"))
        if travel in ("forward", "backward") and lid and (travel == "backward") == (lid < 0):
            n += 1
    return n


def build_with_roadrunner(osm_path: str, bbox, net_path: str, netconvert: str) -> dict:
    """The .xodr from RoadRunner and the .net.xml from it (see the module text); returns the files and counts."""
    paths = build_paths(net_path)
    scene = os.path.basename(net_path)[: -len(".net.xml")]
    report: dict = {}

    with spinner("  - Cutting the OSM to the area"):
        if bbox is not None:
            report["clip"] = clip_osm(osm_path, paths["clip"], bbox)
        else:
            shutil.copyfile(osm_path, paths["clip"])
    started = False
    try:
        with spinner("  - Starting a new RoadRunner (any one running is closed first)"):
            report["roadrunner before"] = api.fresh_start()
            started = report["roadrunner started"] = True
            api.new_scene()
        with spinner("  - RoadRunner building the scene from the OSM"):
            report["roadrunner seconds"] = api.scene_from_osm(paths["clip"], scene, paths["xodr"])
        report["apart"] = keep_apart(paths)
        with spinner("  - Joining the merges RoadRunner draws as a pinch"):
            report["merges"] = merges.join_merges(paths["xodr"], paths["xodr"])
        with spinner("  - Smoothing heights steeper than a road can be"):
            report["grades"] = grades.smooth_grades(paths["xodr"], paths["xodr"])
        report.update(net_from_xodr(net_path, netconvert))
        changed = bool(report["apart"]["first build"]["road pairs"] or report["merges"].get("merges joined")
                       or report["grades"]["stretches smoothed"])
        report.update(signals_and_scene(paths, scene, net_path, changed))
    finally:
        # The build's own RoadRunner is closed when the build is done, whether it got through or not: it holds 8 to
        # 11 GB on a shared PC (since 2026-11-05).
        if started:
            with spinner("  - Closing the RoadRunner this build started"):
                report["roadrunner closed"] = api.close()
    print_ui("RoadRunner", summary_lines(report), detail=True)
    return {"xodr": paths["xodr"], "scene": scene, "paths": paths, "report": report}


def keep_apart(paths: dict) -> dict:
    """Step 3: lanes of two roads kept off each other in RoadRunner's .xodr (apart.py); the OSM is not changed and
    RoadRunner builds once. 1: lanes moved aside in the .xodr. 2: short roads still squeezed between junctions
    folded into them, then rule 1 once more if anything is left. Until 2026-11-04 a rule between these moved the
    OSM lines of the pairs rule 1 left and had RoadRunner build again. Returns counts; the
    .xodr has changed when the first build had road pairs."""
    out = {"first build": apart.overlap_count(paths["xodr"])}
    if out["first build"]["road pairs"]:
        with spinner("  - Moving lanes aside in the .xodr where lanes of two roads lie on each other"):
            out["shift"] = apart.shift_lanes(paths["xodr"], paths["clip"], paths["shifted"])
            out["shift"]["road pairs left"] = len(apart.overlap_pairs(paths["shifted"]))
        shutil.copyfile(paths["shifted"], paths["xodr"])
        if out["shift"]["road pairs left"]:
            with spinner("  - Folding short roads still squeezed between junctions into them"):
                out["fold"] = apart.fold_squeezed(paths["xodr"], paths["xodr"], paths["clip"])
            if out["fold"].get("short roads folded") and apart.overlap_pairs(paths["xodr"]):
                with spinner("  - Moving lanes aside in the .xodr once more"):
                    out["shift after fold"] = apart.shift_lanes(paths["xodr"], paths["clip"], paths["xodr"])
    out["left"] = apart.overlap_count(paths["xodr"])
    return out


def signals_and_scene(paths: dict, scene: str, net_path: str, changed: bool) -> dict:
    """Step 10: SUMO's traffic lights put into the .xodr as signals (signals.py), read from the finished .net.xml.
    When this or steps 3 and 4 (changed) changed the .xodr, RoadRunner reads it back as the saved scene: the
    scene its OSM import saved has no moves, folds, smoothed heights or signals. Returns counts."""
    out = {}
    with spinner("  - SUMO's traffic lights into the .xodr as signals"):
        out["signals"] = signals.add_signals(paths["xodr"], net_path, paths["xodr"])
    if changed or out["signals"]["signals"]:
        with spinner("  - RoadRunner reading the final .xodr back as the saved scene"):
            out["scene from the .xodr"] = api.scene_from_xodr(paths["xodr"], scene)
    return out


def net_from_xodr(net_path: str, netconvert: str) -> dict:
    """Steps 5 to 9: <prefix>.net.xml from RoadRunner's <prefix>.xodr and the OSM it was built from,
    <prefix>.clip.osm (both beside net_path). Returns the counts."""
    paths = build_paths(net_path)
    report: dict = {"lanes against their side": lanes_against_their_side(paths["xodr"])}
    with spinner("  - Folding roads under 1 m into their junctions"):
        report["fold"] = fold(paths["xodr"], paths["folded"])
        # an .xodr from an earlier build has step 10's signals; netconvert would light those junctions itself
        signals.strip_signals(paths["folded"])
    with spinner("  - Junction outlines and netconvert's first run"):
        shapes, outline_report = junction_shapes(paths["folded"])
        write_node_shapes(paths["shapes"], shapes, 2)
        report["outlines"] = dict(outline_report)
        run_netconvert(netconvert, paths["folded"], paths["pass1"], [paths["shapes"]])
    with spinner("  - Lane shapes, joints and connections from the .xodr"):
        write_lane_shapes(paths["lanes"], lane_shapes(paths["folded"], paths["pass1"]))
        write_node_shapes(paths["joints"], joint_shapes(paths["folded"], paths["pass1"]), 3)
        text, _ = connection_patch(paths["folded"], paths["pass1"], set())
        Path(paths["connections"]).write_text(text, encoding="utf-8")
        run_netconvert(netconvert, paths["folded"], paths["plain"], [paths["shapes"], paths["joints"]],
                       [paths["lanes"]], [paths["connections"]])
    with spinner("  - Putting the OSM names, speeds, signals and turn restrictions back"):
        report["osm"] = osm_patches(paths["clip"], paths["xodr"], paths["plain"], paths["osminfo"],
                                    typemap_for(netconvert))
    with spinner("  - The SUMO network with all of it"):
        restricted = {(d.get("from"), d.get("to"))
                      for d in ET.parse(paths["osminfo"] + ".con.xml").getroot().findall("delete")}
        text, connections = connection_patch(paths["folded"], paths["pass1"], restricted)
        Path(paths["connections"]).write_text(text, encoding="utf-8")
        report["connections"] = dict(connections)
        run_netconvert(netconvert, paths["folded"], net_path,
                       [paths["shapes"], paths["joints"], paths["osminfo"] + ".nod.xml"],
                       [paths["lanes"], paths["osminfo"] + ".edg.xml"],
                       [paths["connections"], paths["osminfo"] + ".con.xml"], config=paths["config"])
    for name in ("pass1", "plain"):
        if os.path.isfile(paths[name]):
            os.remove(paths[name])
    return report


def opendrive_lines(xodr_path: str, counts: dict, scene: str) -> list[str]:
    """What the build reports about RoadRunner's .xodr (counts from opendrive.summarize_opendrive)."""
    return [
        f"  File                      : {xodr_path}",
        f"  OpenDRIVE version         : {counts['version'] or 'unknown'}",
        f"  Roads                     : {counts['roads'] - counts['connecting_roads']:,} (RoadRunner's: a two-way "
        "street is one road)",
        f"  Junction connecting roads : {counts['connecting_roads']:,}",
        f"  Junctions                 : {counts['junctions']:,}",
        f"  Signals                   : {counts['signals']:,} (RoadRunner's OSM import places none; SUMO's traffic "
        "lights come from the OSM)",
        f"  Geo reference             : {'yes' if counts['geo_reference'] else 'no'}",
        f"  RoadRunner scene          : {scene}, saved in {api.project_dir()}",
    ]


def summary_lines(report: dict) -> list[str]:
    # No file paths: the files of the steps are in the build's work folder, deleted when it ends (build.py).
    clip, fold_r, outl, con, osm = (report.get(k, {}) for k in ("clip", "fold", "outlines", "connections", "osm"))
    seconds = report.get("roadrunner seconds", {})
    missed = con.get("of them netconvert's first run missed", 0)
    deleted = con.get("netconvert's own, deleted", 0)
    lines = []
    if clip:
        lines.append(f"  OSM cut to the area      : {clip['ways kept']} of {clip['ways in']} ways "
                     f"({clip['ways trimmed']} trimmed at the edge)")
    lines += [
        f"  RoadRunner scene         : import {seconds.get('import', '?')} s, save {seconds.get('save', '?')} s, "
        f"export {seconds.get('export', '?')} s",
        "  RoadRunner itself        : a new one for this build"
        + (" (the one open was told to exit first)" if report.get("roadrunner before", {}).get("told to exit") else "")
        + (" (one still running was ended first)" if report.get("roadrunner before", {}).get("ended") else "")
        + (", closed when the build was done" if report.get("roadrunner closed") else
           ", no longer answering at the end"),
        f"  Roads under 1 m folded   : {fold_r.get('tiny roads folded', 0)}, and "
        f"{fold_r.get('roads with both ends on one junction folded', 0)} left with both ends on one junction "
        f"({fold_r.get('junctions merged away', 0)} junctions joined, {fold_r.get('paths through them', 0)} paths "
        f"redrawn through them)",
        f"  Junction outlines        : {outl.get('junction outlines', 0)}, "
        f"{outl.get('outlines with lanes kept clear', 0)} kept clear of the lanes meeting them but at their ends",
        f"  Junction connections     : {con.get('movements', 0)}, every one the .xodr's lane to lane "
        f"({missed} netconvert had missed, {deleted} of its own deleted, "
        f"{con.get('left out (turn restriction)', 0)} left out for OSM turn restrictions)",
        f"  OSM information          : names on {osm.get('edges with a name', 0)} edges, maxspeed on "
        f"{osm.get('edges with maxspeed', 0)}, traffic lights at {osm.get('junctions with traffic lights', 0)} "
        f"junctions, {osm.get('restrictions applied', 0)} turn restrictions applied",
    ]
    ap = report.get("apart", {})
    if ap:
        first, left = ap.get("first build", {}), ap.get("left", {})
        lines.append(f"  Lanes on another road's  : {first.get('road pairs', 0)} road pairs, {first.get('m2', 0)} m2 "
                     f"in RoadRunner's first build -> {left.get('road pairs', 0)} pairs, {left.get('m2', 0)} m2")
        if "shift" in ap:
            sh = ap["shift"]
            lines.append(f"    1. Lanes moved aside   : {sh.get('roads moved', 0)} roads (largest {sh.get('largest move m', 0)}"
                         f" m); {sh.get('road pairs left', 0)} pairs left")
        if "fold" in ap:
            lines.append(f"    2. Short roads folded  : {ap['fold'].get('short roads folded', 0)} squeezed between "
                         f"junctions ({ap['fold'].get('junctions joined', 0)} junctions joined)")
        if left.get("crossing pairs left (height)"):
            lines.append(f"    Left as they are       : {left['crossing pairs left (height)']} pairs of roads crossing "
                         f"at the same height ({left['crossing m2']} m2), a matter of height, not of moving aside")
    mg = report.get("merges", {})
    if mg.get("paths narrowing to nothing"):
        lines.append(f"  Merges drawn as a pinch  : {mg['paths narrowing to nothing']} junction paths narrowing to "
                     f"nothing -> {mg.get('merges joined', 0)} run on into a full lane, "
                     f"{mg.get('paths added for lanes with none', 0)} paths added for lanes that had none")
    gr = report.get("grades", {})
    if gr:
        line = (f"  Heights too steep        : {gr['stretches']} stretches over {gr['limit %']} % -> "
                f"{gr['stretches smoothed']} smoothed on {gr['roads smoothed']} roads "
                f"({gr.get('stretches widened', 0)} spread beyond the steep records; largest change "
                f"{gr['largest change m']} m)")
        if gr["level changes left"]:
            line += (f"; {gr['level changes left']} changes of level left as they are, too steep between two "
                     f"junction ends (largest {gr['largest level change left m']} m within {gr['its length m']} m)")
        lines.append(line)
    sg = report.get("signals", {})
    if sg:
        lines.append(f"  Traffic lights in .xodr : {sg['signals']} signals at the approaches SUMO's {sg['programs']} "
                     f"programs control ({sg['links shown']} links), {sg['controllers']} controllers; no timing "
                     f"(SUMO's lights are actuated)")
    if "scene from the .xodr" in report:
        sc = report["scene from the .xodr"]
        lines.append(f"  Saved scene              : read back from the final .xodr (import {sc.get('import', '?')} s, "
                     f"save {sc.get('save', '?')} s), in place of RoadRunner's OSM build")
    if report.get("lanes against their side"):
        lines.append(f"  Warning: RoadRunner marks {report['lanes against their side']} lanes as driven against "
                     "their side; netconvert reads the side, so those lanes may run the wrong way in SUMO.")
    return lines
