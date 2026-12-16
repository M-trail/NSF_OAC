"""
File: generation/network_fixes/pipeline.py

Purpose:
- The fix_for_3d characteristic: the build's network is converted again with
  every fix, so the SUMO network and the .xodr written with it are one network
  that also looks right in 3D. Every fix goes into a copy of the OSM or into
  netconvert's own node, edge and connection files, and the last conversion
  writes both files in one run - the .xodr is never fixed alone.

Steps (each conversion is the build's own: its characteristics, its area box,
the .xodr written in the same run):
 0. lane counts the OSM arrows give a road the OSM gives none (lane_counts.py)
 1. links beside their road the ramp fix does not take (links.py)
 2. junctions too close together joined (joins.py)
 3. the ramp fix (ramp_merge.py)
 4. a street's two carriageways pushed apart where they split (carriageways.py)
 5. bridges raised and tunnels lowered, planned per junction (heights.py)
 6. netconvert's acceleration lanes written into the OSM (accel_lanes.py)
 7. lanes from the OSM arrows where netconvert gave the arrows up (arrows.py),
    and the turns the OSM turn restrictions forbid that it left (restrictions.py)
 8. lanes that end with nowhere to go merged (merges.py)
 9. half-lane steps at road joints removed (steps.py)
Steps 0, 1, 2 and 7 keep only the changes that leave every nearby trip as it
was (trips.py): the place whose change moved the most trips is put back, one at
a time, until none does. A trip through a turn the OSM forbids - by a turn
restriction, or by the arrows of a road with every lane marked - is not counted.

Written beside the build: <prefix>.fixed.osm.xml, .fixed.nod.xml, .fixed.edg.xml
and .fixed.con.xml, which the last conversion reads, so the .netccfg
reproduces the delivered network. The conversions in between go to a
temporary folder in the output folder, removed afterwards.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET

from ...shared import ui
from ..netconvert import netconvert_sidecar_paths, run_netconvert
from ..opendrive import opendrive_flags
from ..progress import print_ui, spinner
from . import (accel_lanes, arrows, carriageways, heights, joins, lane_counts, links, merges, overlaps, ramp_merge,
               restrictions, steps, trips)

_TITLE = "Network fixes for 3D"
_UNKNOWN = re.compile(r"The connection-(?:source|destination) edge '([^']+)' is not known")
_FROM = re.compile(r'from="([^"]+)"')
_TO = re.compile(r' to="([^"]+)"')


def fixed_input_paths(net_path: str) -> dict[str, str]:
    """The fixed inputs the delivered conversion reads, named off the build's prefix."""
    stem = net_path[: -len(".net.xml")] if net_path.endswith(".net.xml") else os.path.splitext(net_path)[0]
    return {"osm": f"{stem}.fixed.osm.xml", "joins": f"{stem}.fixed.nod.xml",
            "edges": f"{stem}.fixed.edg.xml", "connections": f"{stem}.fixed.con.xml"}


def fix_network(osm_path: str, net_path: str, netconvert: str, netconvert_options: list[str] | None,
                clip_flags: list[str]) -> bool:
    """Convert the build again with every fix.

    net_path holds the build's conversion of osm_path on entry. On return it holds the fixed
    network (True), or - when a step fails - the build's plain conversion again (False). Like the
    .xodr, this never stops a build.
    """
    try:
        import numpy  # noqa: F401
        import pyproj  # noqa: F401
        import shapely  # noqa: F401
    except ImportError:
        ui.notice("fix_for_3d needs numpy, shapely and pyproj, which are not installed. "
                  "The network was built without it.")
        return False
    out_dir = os.path.dirname(os.path.abspath(net_path))
    try:
        with tempfile.TemporaryDirectory(dir=out_dir, prefix="fixes_", ignore_cleanup_errors=True) as work:
            lines = _run(osm_path, net_path, netconvert, netconvert_options, clip_flags, work)
        print_ui(_TITLE, lines)
        return True
    except Exception as exc:
        ui.notice(f"fix_for_3d stopped: {exc}. The network is the one converted from the OSM as downloaded.")
        for path in fixed_input_paths(net_path).values():
            if os.path.isfile(path):
                os.remove(path)
        run_netconvert(osm_path, net_path, netconvert, netconvert_options,
                       extra_flags=clip_flags + opendrive_flags(net_path))
        return False
    finally:
        trips.forget()


def _connection_lines(path: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return [ln.rstrip("\n") for ln in f if "<connection " in ln]


def _allowed(lines: list[str], forbidden: set[tuple[str, str]]) -> list[str]:
    """The connection lines that are not a turn in forbidden."""
    return [ln for ln in lines if (_FROM.search(ln).group(1), _TO.search(ln).group(1)) not in forbidden]


def _write_connections(path: str, lines: list[str]) -> str:
    with open(path, "w", encoding="utf-8") as f:
        f.write("<connections>\n" + "".join(ln + "\n" for ln in lines) + "</connections>\n")
    return path


def _run(osm_path, net_path, netconvert, options, clip_flags, work) -> list[str]:
    lines: list[str] = []
    left_alone: set[str] = set()        # roads whose connections name an edge made during the conversion

    def path(name):
        return os.path.join(work, name)

    def flags(net, joins_file=None, edges=None, cons=None, elevation=False):
        f = clip_flags + opendrive_flags(net) + ["--aggregate-warnings", "-1"]
        f += ["--node-files", joins_file] if joins_file else []
        f += ["--edge-files", edges] if edges else []
        f += ["--connection-files", cons] if cons else []
        f += ["--osm.elevation", "true"] if elevation else []
        return f

    def build(osm, net, **kw):
        """Convert. A road whose connections name an edge netconvert only makes during the
        conversion (ramps.guess's) cannot be given them: its lines are dropped and it is left
        to netconvert."""
        for _ in range(5):
            try:
                run_netconvert(osm, net, netconvert, options, extra_flags=flags(net, **kw))
                return net
            except RuntimeError:
                with open(netconvert_sidecar_paths(net)["log"], encoding="utf-8", errors="replace") as f:
                    unknown = set(_UNKNOWN.findall(f.read()))
                if not unknown or not kw.get("cons"):
                    raise
                old = _connection_lines(kw["cons"])
                roads = {_FROM.search(ln).group(1) for ln in old if any(f'"{u}"' in ln for u in unknown)}
                _write_connections(kw["cons"], [ln for ln in old if _FROM.search(ln).group(1) not in roads])
                left_alone.update(roads)
        raise RuntimeError("netconvert kept failing")

    def keep_trips(before, make, items, ruled_out=frozenset()):
        """(the items kept, their network, a line for each put back). A trip through a turn in ruled_out,
        which the OSM forbids, is not counted."""
        items, back = list(items), []
        for _ in range(len(items) + 1):
            net = make(items)
            if not items:
                return items, net, back
            result = trips.changed_places(before, net, {i["name"]: i["junctions"] for i in items}, ruled_out)
            bad = {n: lost + new for n, (lost, new) in result.items() if lost or new}
            if not bad:
                return items, net, back
            worst = max(bad, key=bad.get)
            back.append(f"    put back: {worst} ({bad[worst]} trips nearby changed)")
            items = [i for i in items if i["name"] != worst]
        return items, make(items), back

    def add(heading, module_lines):
        lines.append(heading)
        lines.extend("  " + ln for ln in module_lines)

    # the build's own conversion of the OSM as downloaded
    s0 = net_path
    with spinner("  - Fixing for 3D: measuring lanes lying on each other"):
        rows0 = overlaps.survey(s0)

    # 0. lane counts the OSM arrows give a road the OSM gives none
    counts = lane_counts.find_lane_counts(s0, osm_path)
    osm0, net0, rows, taken = osm_path, s0, rows0, {}
    if counts:
        report = []

        def make_counts(items):
            report[:] = lane_counts.write_lane_counts(osm_path, path("s0.osm.xml"), [i["case"] for i in items])
            return build(path("s0.osm.xml"), path("s0.net.xml"))

        kept, net0, back = keep_trips(s0, make_counts, [{"name": c["edge"], "junctions": [c["junction"]], "case": c}
                                                        for c in counts])
        osm0, rows = path("s0.osm.xml"), overlaps.survey(net0)
        taken = lane_counts.turns_taken(s0, net0, osm0, {i["case"]["junction"] for i in kept})
        add(f"  0. Roads given the lanes the OSM arrows send straight on into them: {len(kept)} of {len(counts)}", report)
        lines.extend(back)
        if taken:
            lines.append(f"    Turns this took from a road with an unmarked lane, given back in step 7: "
                         f"{', '.join(f'{r} -> {t}' for r in sorted(taken) for t in sorted({x[1] for x in taken[r]}))}")
    else:
        lines.append("  0. Roads given the lanes the OSM arrows send straight on into them: none")
    with spinner("  - Fixing for 3D: looking for links beside their road"):
        cands = links.find_links(osm0, net0, rows)

    # 1. links beside their road
    def make_links(items):
        if items:
            links.move_links(osm0, net0, path("s1.osm.xml"), [i["case"] for i in items])
        else:
            shutil.copyfile(osm0, path("s1.osm.xml"))
        return build(path("s1.osm.xml"), path("s1.net.xml"))

    kept, s1, back = keep_trips(net0, make_links, [{"name": c["case"], "junctions": [c["junction"]], "case": c["case"]}
                                                   for c in cands])
    lines.append(f"  1. Links beside their road moved: {len(kept)} of {len(cands)}")
    lines.extend(back)

    # 2. junctions too close together joined
    with spinner("  - Fixing for 3D: looking for junctions too close together"):
        found = joins.find_joins(s1, netconvert_sidecar_paths(s1)["joins"], overlaps.survey(s1))
    joins_file = path("joins.nod.xml")

    def make_joins(items):
        joins.write_joins([i["nodes"] for i in items], joins_file)
        return build(path("s1.osm.xml"), path("s2.net.xml"), joins_file=joins_file)

    kept_joins, _, back = keep_trips(s1, make_joins, [{"name": " + ".join(j), "junctions": j, "nodes": j}
                                                      for j in found])
    joins.write_joins([i["nodes"] for i in kept_joins], joins_file)
    lines.append(f"  2. Junctions too close together joined: {len(kept_joins)} of {len(found)}")
    lines.extend(back)

    # 3. the ramp fix
    shutil.copyfile(path("s1.osm.xml"), path("s3.osm.xml"))
    s3 = build(path("s3.osm.xml"), path("s3.net.xml"), joins_file=joins_file)
    moves = ramp_merge.fix_ramp_merges(path("s3.osm.xml"), s3, netconvert, options,
                                       extra_flags=flags(s3, joins_file=joins_file))
    s3_osm = ramp_merge.ramp_fix_osm_path(path("s3.osm.xml")) if moves else path("s3.osm.xml")
    lines.append(f"  3. Ramps moved to join or leave where their lanes meet the road: {len(moves)}")

    # 4. carriageways pushed apart
    pairs = carriageways.find_pairs(s3_osm, s3)
    if pairs:
        add(f"  4. Streets whose two carriageways lay on each other, pushed apart: {len(pairs)}",
            carriageways.separate(s3_osm, s3, path("s4.osm.xml"), [p["case"] for p in pairs]))
    else:
        shutil.copyfile(s3_osm, path("s4.osm.xml"))
        lines.append("  4. Streets whose two carriageways lay on each other: none")

    # 5. bridge and tunnel heights
    flat = build(path("s4.osm.xml"), path("s5flat.net.xml"), joins_file=joins_file)
    with spinner("  - Fixing for 3D: raising bridges, lowering tunnels"):
        add("  5. Bridges raised above the roads they cross, tunnels lowered below them:",
            heights.plan_heights(path("s4.osm.xml"), flat, netconvert_sidecar_paths(flat)["joins"], path("s5.osm.xml")))
    v = build(path("s5.osm.xml"), path("v.net.xml"), joins_file=joins_file, elevation=True)

    # 6. acceleration lanes written into the OSM
    a_osm, patch = path("a.osm.xml"), path("patch.edg.xml")
    pieces, accel = accel_lanes.write_accel_lanes(v, path("s5.osm.xml"), a_osm)
    a = build(a_osm, path("a.net.xml"), joins_file=joins_file, elevation=True)
    accel += accel_lanes.place_like_ramps_guess(v, a, a_osm, pieces, patch)
    add(f"  6. Acceleration lanes written into the OSM, so their ends can be reached: {len(pieces)}", accel)
    # the turns the lane counts of step 0 took from a road with an unmarked lane, given back
    given = lane_counts.give_back(a, a_osm, taken) if taken else {}
    restore = _write_connections(path("restore.con.xml"), [ln for r in sorted(given) for ln in given[r]])
    b = build(a_osm, path("b.net.xml"), joins_file=joins_file, edges=patch, cons=restore if given else None,
              elevation=True)

    # 7. lanes from the OSM arrows, and the turns the OSM turn restrictions forbid that netconvert left
    by_road, arrow_report, ruled_out = arrows.lanes_from_arrows(b, a_osm, netconvert_sidecar_paths(b)["log"],
                                                                netconvert_sidecar_paths(b)["joins"])
    forbidden, restriction_report = restrictions.forbidden_turns(b, a_osm, netconvert_sidecar_paths(b)["joins"])
    cut = restrictions.without(b, forbidden)
    ends = {e.get("id"): e.get("to") for e in ET.parse(b).getroot().findall("edge")}
    arrow_file = path("arrows.con.xml")

    def make_arrows(items):
        keep = {i["name"] for i in items}
        others = {**cut, **given}                    # a road given a turn back has its forbidden ones taken out below
        _write_connections(arrow_file, _allowed([ln for r in by_road if r in keep for ln in by_road[r]]
                                                + [ln for r in sorted(others) if r not in keep for ln in others[r]],
                                                forbidden))
        return build(a_osm, path("c.net.xml"), joins_file=joins_file, edges=patch, cons=arrow_file, elevation=True)

    kept_arrows, c, back = keep_trips(b, make_arrows, [{"name": r, "junctions": [ends[r]]} for r in sorted(by_road)],
                                      ruled_out | forbidden)
    add(f"  7. Roads given their lanes from the OSM arrows: {len(kept_arrows)} of {len(by_road)}", arrow_report)
    lines.extend(back)
    lines.extend("  " + ln for ln in restriction_report)

    # 8. lanes with nowhere to go merged
    merge_file, cons = path("merge.con.xml"), path("all.con.xml")
    add("  8. Lanes that ended with nowhere to go:", merges.merge_dead_lanes(c, a_osm, merge_file))
    merge_lines = _allowed(_connection_lines(merge_file), forbidden)
    merged = {_FROM.search(ln).group(1) for ln in merge_lines}
    _write_connections(cons, [ln for ln in _connection_lines(arrow_file) if _FROM.search(ln).group(1) not in merged]
                       + merge_lines)
    d = build(a_osm, path("d.net.xml"), joins_file=joins_file, edges=patch, cons=cons, elevation=True)

    # 9. half-lane steps at road joints
    patch2 = path("patch2.edg.xml")
    add("  9. Half-lane steps at road joints:",
        steps.patch_steps(d, netconvert_sidecar_paths(d)["joins"], a_osm, patch, patch2))

    # the delivered conversion, from the fixed inputs beside the build
    fixed = fixed_input_paths(net_path)
    for src, key in ((a_osm, "osm"), (joins_file, "joins"), (patch2, "edges"), (cons, "connections")):
        shutil.copyfile(src, fixed[key])
    build(fixed["osm"], net_path, joins_file=fixed["joins"], edges=fixed["edges"], cons=fixed["connections"],
          elevation=True)
    with spinner("  - Fixing for 3D: measuring lanes lying on each other"):
        before = overlaps.touching_m2(rows0)
        after = overlaps.touching_m2(overlaps.survey(net_path))
    if left_alone:
        lines.append(f"  Left to netconvert, their connections naming a road it makes while converting: "
                     f"{', '.join(sorted(left_alone))}")
    lines += [
        f"  Lanes lying on each other where they touch in 3D: {before[0]} pairs, {before[1]:,.0f} m2"
        f" -> {after[0]} pairs, {after[1]:,.0f} m2",
        f"  Converted from {os.path.basename(fixed['osm'])} with its .fixed.nod/.edg/.con.xml;",
        "  the .netccfg names them, so it reproduces this network.",
    ]
    return lines
