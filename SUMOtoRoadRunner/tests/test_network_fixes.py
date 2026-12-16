"""Check fix_for_3d, the network fixes SUMOtoRoadRunner adds (sumotoroadrunner/generation/network_fixes/).

Most checks do not need SUMO. The last group converts a small
made-up OSM file with the real netconvert, and is skipped when SUMO is not
installed.

What is pinned, and why:

- since 2026-11-02 it is not a characteristic but a step of every build
  netconvert makes ('roadrunner' off), run after the conversion and before the
  .xodr is finished;
- when a step fails, or shapely is missing, the build keeps the network as
  first converted and says so; nothing stops the build;
- on hand-made networks: a lane that ends while its road goes on is merged
  into its neighbour, with the road's other connections kept, and a road
  ending in U-turns only is left alone; a road whose OSM arrows netconvert
  gave up gets its lanes from them, a road with one road to go on to does
  not, and a road with every lane marked loses the turn no arrow shows, which
  the trip check is told the OSM rules out, while a second road straight on
  keeps its lane - at a junction joined from three OSM nodes, its tagged way
  ending before the first node where it could go more than one way, the left
  turn there goes and a turn back reached straight on from there stays; a road the OSM gives no lane
  count gets the lanes the arrows before it send straight on, written as its
  lanes tag, and a turn that takes from a road with an unmarked lane is given
  back; the turns the OSM turn restrictions forbid are found at a node,
  for an only_, and over a way only the from-road enters, and one over a way
  another road enters is left; the joins file is netconvert's <join nodes=".."/>;
- converted for real, a motorway with a ramp drawn 3 m beside it, a road
  bridging it and a road passing under it in a tunnel: the ramp's lanes stop
  lying on the motorway's, the bridge is raised and the tunnel lowered 5.5 m
  or more in the .net.xml and the .xodr alike, the downloaded OSM is not
  touched, the fixed inputs are written beside the network, the .netccfg
  names them, and no working folder is left behind;
- a whole build made this way, from a stubbed download, leaves the OSM, the
  network and its .xodr in the output folder and nothing else, and no work
  folder, also when it stops.

    python -m tests.test_network_fixes
"""
import inspect
import math
import os
import re
import shutil
import sys
import tempfile
from unittest import mock

from sumotoroadrunner.generation import build as B
from sumotoroadrunner.generation import netconvert as N
from sumotoroadrunner.generation import network_fixes as F
from sumotoroadrunner.generation.network_fixes import pipeline

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


# 1. A step of every netconvert build, not a characteristic (since 2026-11-02).
check("fix_for_3d is not a characteristic",
      "fix_for_3d" not in N.NETCONVERT_TOGGLE_ORDER)
check("asking for it or against it does not change the first conversion",
      N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml", ["fix_for_3d"])
      == N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml", ["-fix_for_3d"])
      == N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml"))
check("the fixed inputs are named off the build's prefix",
      F.fixed_input_paths(os.path.join("out", "CP_2610271200.net.xml")) == {
          "osm": os.path.join("out", "CP_2610271200.fixed.osm.xml"),
          "joins": os.path.join("out", "CP_2610271200.fixed.nod.xml"),
          "edges": os.path.join("out", "CP_2610271200.fixed.edg.xml"),
          "connections": os.path.join("out", "CP_2610271200.fixed.con.xml")})



# 2. Wiring.
source = inspect.getsource(B.build_sumo_from_area)
check("the build runs the fixes after converting and before the .xodr is finished",
      0 < source.index("run_netconvert(") < source.index("fix_network(") < source.index("finish_opendrive(net_path)"))
check("on every build netconvert makes, with no switch",
      '"fix_for_3d" in resolve_netconvert_options' not in source)
check("with the build's own area clip", "fix_network(osm_path, net_path, netconvert, netconvert_options, "
      "bbox_clip_options(bbox))" in source)
check("and its fixed inputs are not kept: they go with the build's work folder", "Fixed OSM XML" not in source)

# A failing step leaves the plain network: the fixed inputs go, and the build's own conversion is run again.
work = tempfile.mkdtemp(prefix="sumotoroadrunner_test_fixes_")
net = os.path.join(work, "a.net.xml")
leftover = F.fixed_input_paths(net)["osm"]
open(leftover, "w").close()
notices = []
with mock.patch.object(pipeline, "_run", side_effect=RuntimeError("a step broke")), \
        mock.patch.object(pipeline.ui, "notice", side_effect=notices.append), \
        mock.patch.object(pipeline, "run_netconvert") as again:
    result = F.fix_network(os.path.join(work, "a.osm.xml"), net, "netconvert", None, ["--clip"])
check("a failing step returns False and says what happened",
      result is False and any("a step broke" in n for n in notices), str(notices))
check("the half-written fixed inputs are removed", not os.path.exists(leftover))
check("and the build's own conversion is run again, with the area clip and the .xodr",
      again.call_count == 1 and again.call_args.kwargs["extra_flags"][0] == "--clip"
      and "--opendrive-output" in again.call_args.kwargs["extra_flags"], str(again.call_args))
check("no working folder is left in the output folder", not [d for d in os.listdir(work) if d.startswith("fixes_")])

try:
    import numpy  # noqa: F401
    import pyproj  # noqa: F401
    import shapely  # noqa: F401
    HAVE_SHAPELY = True
except ImportError:
    HAVE_SHAPELY = False
notices = []
with mock.patch.dict(sys.modules, {"shapely": None}), \
        mock.patch.object(pipeline.ui, "notice", side_effect=notices.append), \
        mock.patch.object(pipeline, "run_netconvert") as never:
    result = F.fix_network("a.osm.xml", net, "netconvert", None, [])
check("without shapely it says so and leaves the build alone",
      result is False and not never.called and any("shapely" in n for n in notices), str(notices))


# 3. The rules on hand-made networks.
def lane(eid, index, points, length=100.0):
    shape = " ".join(f"{x},{y}" for x, y in points)
    return f'<lane id="{eid}_{index}" index="{index}" speed="13.89" length="{length}" shape="{shape}"/>'


def edge(eid, frm, to, lanes):
    return f'<edge id="{eid}" from="{frm}" to="{to}" priority="1">' + "".join(lanes) + "</edge>"


def write(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


LOCATION = '<location netOffset="0.00,0.00" convBoundary="0,0,300,300" origBoundary="0,0,300,300" projParameter="!"/>'


def connection_lines(path):
    with open(path, encoding="utf-8") as handle:
        return sorted(re.findall(r'<connection from="[^"]+" to="[^"]+" fromLane="\d+" toLane="\d+"/>', handle.read()))


if not HAVE_SHAPELY:
    print("shapely not installed: the hand-made network checks are skipped")
else:
    from sumotoroadrunner.generation.network_fixes import arrows, joins, merges

    # A two-lane road whose left lane has nowhere to go while its road goes on, and a road ending in U-turns.
    merge_net = write(os.path.join(work, "merge.net.xml"), "<net>" + LOCATION + "".join([
        edge("100", "J0", "J1", [lane("100", 0, [(0, 0), (100, 0)]), lane("100", 1, [(0, 3.2), (100, 3.2)])]),
        edge("200", "J1", "J2", [lane("200", 0, [(110, 0), (200, 0)])]),
        edge("300", "J2", "J3", [lane("300", 0, [(210, 0), (300, 0)])]),
        edge("-300", "J3", "J2", [lane("-300", 0, [(300, 3.2), (210, 3.2)])]),
        '<connection from="100" to="200" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="200" to="300" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="300" to="-300" fromLane="0" toLane="0" dir="t"/>',
    ]) + "</net>")
    merge_osm = write(os.path.join(work, "merge.osm.xml"), '<osm><way id="100"/><way id="200"/><way id="300"/></osm>')
    merge_con = os.path.join(work, "merge.con.xml")
    report = merges.merge_dead_lanes(merge_net, merge_osm, merge_con)
    check("a lane that ends while its road goes on is merged into its neighbour's way on",
          connection_lines(merge_con) == sorted([
              '<connection from="100" to="200" fromLane="0" toLane="0"/>',
              '<connection from="100" to="200" fromLane="1" toLane="0"/>']), str(connection_lines(merge_con)))
    check("a road ending in U-turns only is a road end, not a lane with nowhere to go",
          "-300" not in open(merge_con, encoding="utf-8").read() and "on 1 roads" in report[0], str(report))

    # A three-lane road meeting a left, a straight-on and a right road; netconvert gave its arrows up.
    arrow_net = write(os.path.join(work, "arrow.net.xml"), "<net>" + LOCATION + "".join([
        edge("100", "J0", "J1", [lane("100", i, [(0, 1.6 + 3.2 * i), (100, 1.6 + 3.2 * i)]) for i in range(3)]),
        edge("200", "J1", "J2", [lane("200", i, [(115, 1.6 + 3.2 * i), (215, 1.6 + 3.2 * i)]) for i in range(2)]),
        edge("300", "J1", "J3", [lane("300", 0, [(108, 12), (108, 112)])]),
        edge("400", "J1", "J4", [lane("400", 0, [(104, -8), (104, -108)])]),
        edge("500", "J5", "J6", [lane("500", i, [(0, 51.6 + 3.2 * i), (100, 51.6 + 3.2 * i)]) for i in range(2)]),
        edge("600", "J6", "J7", [lane("600", i, [(110, 51.6 + 3.2 * i), (210, 51.6 + 3.2 * i)]) for i in range(2)]),
        # every lane marked through, a left road no arrow points to, and a second road straight on (20 degrees)
        edge("700", "J8", "J9", [lane("700", i, [(0, 151.6 + 3.2 * i), (100, 151.6 + 3.2 * i)]) for i in range(2)]),
        edge("800", "J9", "J10", [lane("800", i, [(115, 151.6 + 3.2 * i), (215, 151.6 + 3.2 * i)]) for i in range(2)]),
        edge("900", "J9", "J11", [lane("900", 0, [(108, 162), (108, 262)])]),
        edge("950", "J9", "J12", [lane("950", 0, [(112, 158), (206, 192.2)])]),
        '<connection from="100" to="400" fromLane="0" toLane="0" dir="r"/>',
        '<connection from="100" to="200" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="100" to="200" fromLane="1" toLane="1" dir="s"/>',
        '<connection from="100" to="200" fromLane="2" toLane="1" dir="s"/>',
        '<connection from="100" to="300" fromLane="2" toLane="0" dir="l"/>',
        '<connection from="500" to="600" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="500" to="600" fromLane="1" toLane="1" dir="s"/>',
        '<connection from="700" to="800" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="700" to="900" fromLane="1" toLane="0" dir="l"/>',
        '<connection from="700" to="950" fromLane="1" toLane="0" dir="s"/>',
    ]) + "</net>")
    arrow_osm = write(os.path.join(work, "arrow.osm.xml"),
                      '<osm><way id="100"><tag k="turn:lanes" v="left|through|through;right"/></way>'
                      '<way id="500"><tag k="turn:lanes" v="left|through"/></way>'
                      '<way id="700"><tag k="turn:lanes" v="through|through"/></way></osm>')
    arrow_log = write(os.path.join(work, "arrow.netconvert.log"),
                      "Warning: Cannot apply turn sign information for edge '100'.\n"
                      "Warning: Cannot apply turn sign information for edge '500'.\n"
                      "Warning: Cannot apply turn sign information for edge '700'.\n")
    by_road, report, ruled_out = arrows.lanes_from_arrows(arrow_net, arrow_osm, arrow_log)
    check("a road whose arrows netconvert gave up gets its lanes from them",
          sorted(by_road.get("100", [])) == sorted([
              '    <connection from="100" to="400" fromLane="0" toLane="0"/>',
              '    <connection from="100" to="200" fromLane="0" toLane="0"/>',
              '    <connection from="100" to="200" fromLane="1" toLane="1"/>',
              '    <connection from="100" to="300" fromLane="2" toLane="0"/>']), str(by_road.get("100")))
    check("a road with only one road to go on to is left alone: its arrows are for the junction after",
          "500" not in by_road, str(sorted(by_road)))
    check("a road with every lane marked loses the turn no arrow shows, and the trip check is told so; "
          "a second road straight on keeps its lane",
          sorted(by_road.get("700", [])) == sorted([
              '    <connection from="700" to="800" fromLane="0" toLane="0"/>',
              '    <connection from="700" to="800" fromLane="1" toLane="1"/>',
              '    <connection from="700" to="950" fromLane="1" toLane="0"/>'])
          and ruled_out == {("700", "900")}, f"{by_road.get('700')} {ruled_out}")

    # The same road ending at a junction joined from three OSM nodes, its tagged way (two-way) ending 8 m
    # before the first node where it could go more than one way: there a left road leaves, which no arrow
    # shows, so it goes; at the next node a road turns back, which the car reaches straight on, so it stays.
    eqc = "+proj=eqc +lat_ts=0 +lat_0=0 +lon_0=0 +x_0=0 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    joined_net = write(os.path.join(work, "joined.net.xml"), "<net>" + LOCATION.replace('projParameter="!"', f'projParameter="{eqc}"')
                       + "".join([
        edge("5000", "J50", "cluster_51_52_53", [lane("5000", i, [(0, 1.6 + 3.2 * i), (100, 1.6 + 3.2 * i)]) for i in range(2)]),
        edge("5100", "cluster_51_52_53", "J56", [lane("5100", i, [(140, 1.6 + 3.2 * i), (240, 1.6 + 3.2 * i)])
                                                 for i in range(2)]),
        edge("5200", "cluster_51_52_53", "J54", [lane("5200", 0, [(113, 10), (113, 110)])]),
        edge("5400", "cluster_51_52_53", "J57", [lane("5400", 0, [(133, 12), (33, 14)])]),
        '<connection from="5000" to="5100" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="5000" to="5100" fromLane="1" toLane="1" dir="s"/>',
        '<connection from="5000" to="5200" fromLane="1" toLane="0" dir="l"/>',
        '<connection from="5000" to="5400" fromLane="1" toLane="0" dir="t"/>',
    ]) + "</net>")
    degree = 111319.49                                           # m per degree in the eqc projection above
    joined_osm = write(os.path.join(work, "joined.osm.xml"), "<osm>" + "".join(
        f'<node id="{n}" lat="{y / degree:.8f}" lon="{x / degree:.8f}"/>'
        for n, x, y in ((50, 0, 1.6), (51, 105, 1.6), (52, 113, 1.6), (53, 130, 1.6), (54, 113, 110),
                        (56, 240, 1.6), (57, 33, 14), (58, 121, 1.6), (59, 109, 1.6))) + "".join(
        f'<way id="{w}">' + "".join(f'<nd ref="{n}"/>' for n in refs) + '<tag k="highway" v="primary"/>' + tags + "</way>"
        for w, refs, tags in (("5000", (50, 51), '<tag k="turn:lanes" v="through|through"/>'),
                              ("5001", (51, 59, 52), ""),                              # 58 and 59 only shape their ways
                              ("5002", (52, 58, 53), '<tag k="oneway" v="yes"/>'),
                              ("5100", (53, 56), '<tag k="oneway" v="yes"/>'),
                              ("5200", (52, 54), '<tag k="oneway" v="yes"/>'),
                              ("5400", (53, 57), '<tag k="oneway" v="yes"/>'))) + "</osm>")
    joined_joins = write(os.path.join(work, "joined.joins.nod.xml"), '<nodes><join nodes="51 52 53"/></nodes>')
    joined_log = write(os.path.join(work, "joined.netconvert.log"),
                       "Warning: Cannot apply turn sign information for edge '5000'.\n")
    by_road, _, ruled_out = arrows.lanes_from_arrows(joined_net, joined_osm, joined_log, joined_joins)
    check("at a joined junction a turn goes when no arrow shows it at the first node with more than one way "
          "on; one the car reaches straight on from there stays",
          sorted(by_road.get("5000", [])) == sorted([
              '    <connection from="5000" to="5100" fromLane="0" toLane="0"/>',
              '    <connection from="5000" to="5100" fromLane="1" toLane="1"/>',
              '    <connection from="5000" to="5400" fromLane="1" toLane="0"/>'])
          and ruled_out == {("5000", "5200")}, f"{by_road.get('5000')} {ruled_out}")

    from sumotoroadrunner.generation.network_fixes import lane_counts, restrictions

    # Lane counts: three lanes, two marked through, going straight on into a road the OSM gives no count;
    # one through lane into another; two through lanes into a road the OSM gives one lane.
    count_net = write(os.path.join(work, "count.net.xml"), "<net>" + LOCATION + "".join([
        edge("1000", "J0", "J1", [lane("1000", i, [(0, 1.6 + 3.2 * i), (100, 1.6 + 3.2 * i)]) for i in range(3)]),
        edge("1100", "J1", "J2", [lane("1100", 0, [(115, 1.6), (215, 1.6)])]),
        edge("1200", "J1", "J3", [lane("1200", 0, [(108, 12), (108, 112)])]),
        edge("1300", "J4", "J5", [lane("1300", i, [(0, 51.6 + 3.2 * i), (100, 51.6 + 3.2 * i)]) for i in range(2)]),
        edge("1400", "J5", "J6", [lane("1400", 0, [(115, 51.6), (215, 51.6)])]),
        edge("1500", "J7", "J8", [lane("1500", i, [(0, 101.6 + 3.2 * i), (100, 101.6 + 3.2 * i)]) for i in range(3)]),
        edge("1600", "J8", "J9", [lane("1600", 0, [(115, 101.6), (215, 101.6)])]),
        '<connection from="1000" to="1100" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="1000" to="1100" fromLane="1" toLane="0" dir="s"/>',
        '<connection from="1000" to="1200" fromLane="2" toLane="0" dir="l"/>',
        '<connection from="1300" to="1400" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="1500" to="1600" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="1500" to="1600" fromLane="1" toLane="0" dir="s"/>',
    ]) + "</net>")
    count_osm = write(os.path.join(work, "count.osm.xml"),
                      '<osm><way id="1000"><tag k="highway" v="primary"/><tag k="oneway" v="yes"/>'
                      '<tag k="turn:lanes" v="left|through|through"/></way>'
                      '<way id="1100"><tag k="highway" v="residential"/><tag k="oneway" v="yes"/></way>'
                      '<way id="1300"><tag k="highway" v="primary"/><tag k="oneway" v="yes"/>'
                      '<tag k="turn:lanes" v="left|through"/></way>'
                      '<way id="1400"><tag k="highway" v="residential"/><tag k="oneway" v="yes"/></way>'
                      '<way id="1500"><tag k="highway" v="primary"/><tag k="oneway" v="yes"/>'
                      '<tag k="turn:lanes" v="left|through|through"/></way>'
                      '<way id="1600"><tag k="highway" v="residential"/><tag k="oneway" v="yes"/>'
                      '<tag k="lanes" v="1"/></way></osm>')
    found = lane_counts.find_lane_counts(count_net, count_osm)
    check("a road the OSM gives no lane count gets the lanes the arrows before it send straight on, and only it",
          [(c["edge"], c["lanes"]) for c in found] == [("1100", 2)], str(found))
    lane_counts.write_lane_counts(count_osm, os.path.join(work, "count.fixed.osm.xml"), found)
    check("written into the copy of the OSM as its lanes tag",
          '<tag k="lanes" v="2" />' in open(os.path.join(work, "count.fixed.osm.xml"), encoding="utf-8").read()
          .replace('"/>', '" />'))

    # Turn restrictions: at a node netconvert left (no_left_turn), an only_straight_on, and two over a way -
    # one whose via way only the from-road enters, one another road enters too.
    def junction_el(jid, x, y):
        return f'<junction id="{jid}" type="priority" x="{x}" y="{y}"/>'

    rest_net = write(os.path.join(work, "rest.net.xml"), "<net>" + LOCATION + "".join([
        edge("2000", "19", "20", [lane("2000", 0, [(0, 0), (100, 0)])]),
        edge("2100", "20", "21", [lane("2100", 0, [(110, 0), (210, 0)])]),
        edge("2200", "20", "22", [lane("2200", 0, [(105, 10), (105, 110)])]),
        edge("2300", "23", "20", [lane("2300", 0, [(105, -110), (105, -10)])]),
        edge("2400", "24", "25", [lane("2400", 0, [(0, 200), (100, 200)])]),
        edge("2500", "25", "26", [lane("2500", 0, [(105, 205), (105, 225)])]),
        edge("2600", "26", "27", [lane("2600", 0, [(100, 230), (0, 230)])]),
        edge("2650", "26", "33", [lane("2650", 0, [(110, 230), (210, 230)])]),
        edge("2700", "28", "29", [lane("2700", 0, [(0, 300), (100, 300)])]),
        edge("2800", "29", "30", [lane("2800", 0, [(105, 305), (105, 325)])]),
        edge("2900", "30", "31", [lane("2900", 0, [(100, 330), (0, 330)])]),
        edge("3000", "32", "29", [lane("3000", 0, [(200, 300), (110, 300)])]),
        *[junction_el(j, 0, 0) for j in ("19", "20", "21", "22", "23", "24", "25", "26", "27", "28", "29", "30", "31",
                                         "32", "33")],
        '<connection from="2000" to="2100" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="2000" to="2200" fromLane="0" toLane="0" dir="l"/>',
        '<connection from="2300" to="2100" fromLane="0" toLane="0" dir="r"/>',
        '<connection from="2300" to="2200" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="2400" to="2500" fromLane="0" toLane="0" dir="l"/>',
        '<connection from="2500" to="2600" fromLane="0" toLane="0" dir="l"/>',
        '<connection from="2500" to="2650" fromLane="0" toLane="0" dir="r"/>',
        '<connection from="2700" to="2800" fromLane="0" toLane="0" dir="l"/>',
        '<connection from="3000" to="2800" fromLane="0" toLane="0" dir="r"/>',
        '<connection from="2800" to="2900" fromLane="0" toLane="0" dir="l"/>',
    ]) + "</net>")

    def relation(rid, kind, frm, via, to, via_type="node"):
        return (f'<relation id="{rid}"><member type="way" ref="{frm}" role="from"/>'
                f'<member type="{via_type}" ref="{via}" role="via"/><member type="way" ref="{to}" role="to"/>'
                f'<tag k="type" v="restriction"/><tag k="restriction" v="{kind}"/></relation>')

    rest_osm = write(os.path.join(work, "rest.osm.xml"), "<osm>" + "".join([
        relation(1, "no_left_turn", "2000", "20", "2200"),
        relation(2, "only_straight_on", "2300", "20", "2200"),
        relation(3, "no_u_turn", "2400", "2500", "2600", "way"),
        relation(4, "no_u_turn", "2700", "2800", "2900", "way")]) + "</osm>")
    rest_joins = write(os.path.join(work, "rest.joins.nod.xml"), "<nodes/>")
    forbidden, report = restrictions.forbidden_turns(rest_net, rest_osm, rest_joins)
    check("the turns the OSM restrictions forbid are found: at a node, an only_, and over a way only its from-road "
          "enters", forbidden == {("2000", "2200"), ("2300", "2100"), ("2500", "2600")}, str(sorted(forbidden)))
    check("a restriction over a way another road also enters is left and counted", "left as they are: 1" in report[0],
          str(report))
    cut = restrictions.without(rest_net, forbidden)
    check("each road with a forbidden turn is written with its other connections (a <delete> netconvert drops at a "
          "joined junction)", cut.get("2000") == ['    <connection from="2000" to="2100" fromLane="0" toLane="0"/>']
          and cut.get("2300") == ['    <connection from="2300" to="2200" fromLane="0" toLane="0"/>']
          and cut.get("2500") == ['    <connection from="2500" to="2650" fromLane="0" toLane="0"/>'], str(cut))

    # A turn a road loses once the road ahead is wider (netconvert then reads its unmarked lanes as straight on
    # only) is given back; one from a road with every lane marked is not.
    def turn_net(name, wide, turns):
        return write(os.path.join(work, name), "<net>" + LOCATION + "".join([
            edge("4000", "J40", "J41", [lane("4000", i, [(0, 1.6 + 3.2 * i), (100, 1.6 + 3.2 * i)]) for i in range(3)]),
            edge("4100", "J41", "J42", [lane("4100", i, [(115, 1.6 + 3.2 * i), (215, 1.6 + 3.2 * i)])
                                        for i in range(2 if wide else 1)]),
            edge("4200", "J41", "J43", [lane("4200", 0, [(108, 12), (108, 112)])]),
            edge("4300", "J44", "J41", [lane("4300", i, [(104, -110 + 3.2 * i), (104, -10)]) for i in range(1)]),
            *turns]) + "</net>")

    narrow_net = turn_net("turn0.net.xml", False, [
        '<connection from="4000" to="4100" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="4000" to="4100" fromLane="1" toLane="0" dir="s"/>',
        '<connection from="4000" to="4200" fromLane="2" toLane="0" dir="l"/>',
        '<connection from="4300" to="4200" fromLane="0" toLane="0" dir="s"/>',
        '<connection from="4300" to="4100" fromLane="0" toLane="0" dir="r"/>'])
    wide_net = turn_net("turn1.net.xml", True, [
        '<connection from="4000" to="4100" fromLane="1" toLane="0" dir="s"/>',
        '<connection from="4000" to="4100" fromLane="2" toLane="1" dir="s"/>',
        '<connection from="4300" to="4200" fromLane="0" toLane="0" dir="s"/>'])
    turn_osm = write(os.path.join(work, "turn.osm.xml"),
                     '<osm><way id="4000"><tag k="turn:lanes" v="right||"/></way>'
                     '<way id="4300"><tag k="turn:lanes" v="through"/></way></osm>')
    taken = lane_counts.turns_taken(narrow_net, wide_net, turn_osm, {"J41"})
    check("a turn a road with an unmarked lane lost when the road ahead got wider is found, one with every lane "
          "marked is not", taken == {"4000": {(2, "4200", 0)}}, str(taken))
    given = lane_counts.give_back(wide_net, turn_osm, taken)
    check("and given back with the road's other connections",
          sorted(given.get("4000", [])) == sorted([
              '    <connection from="4000" to="4100" fromLane="1" toLane="0"/>',
              '    <connection from="4000" to="4100" fromLane="2" toLane="1"/>',
              '    <connection from="4000" to="4200" fromLane="2" toLane="0"/>']), str(given))

    joins_file = joins.write_joins([["11", "12"], ["21", "22", "23"]], os.path.join(work, "j.nod.xml"))
    check("the joins file is netconvert's own node file of <join nodes='..'/>",
          re.findall(r'<join nodes="([^"]+)"', open(joins_file, encoding="utf-8").read()) == ["11 12", "21 22 23"])

    # Two pairs of junctions 3 m apart whose paths lie on each other; one of them is a junction
    # ramps.guess makes while converting, which the node file is read too early to name.
    def junction_el(jid, x, y):
        return f'<junction id="{jid}" type="priority" x="{x}" y="{y}"/>'

    close_net = write(os.path.join(work, "close.net.xml"), "<net>" + LOCATION + "".join([
        edge("100", "10", "11", [lane("100", 0, [(0, 0), (3, 0)], length=3.0)]),
        edge("200", "20", "21-AddedOnRampNode", [lane("200", 0, [(0, 50), (3, 50)], length=3.0)]),
        junction_el("10", 0, 0), junction_el("11", 3, 0),
        junction_el("20", 0, 50), junction_el("21-AddedOnRampNode", 3, 50),
    ]) + "</net>")
    close_joins = write(os.path.join(work, "close.joins.nod.xml"), "<nodes/>")
    rows = [{"kind": "paths of two junctions", "lane_a": ":10_0_0", "lane_b": ":11_0_0", "area_m2": 4.0},
            {"kind": "paths of two junctions", "lane_a": ":20_0_0", "lane_b": ":21-AddedOnRampNode_0_0",
             "area_m2": 4.0}]
    found = joins.find_joins(close_net, close_joins, rows)
    check("close junctions whose paths lie on each other are joined, but not a junction netconvert makes "
          "while converting", found == [["10", "11"]], str(found))
shutil.rmtree(work, ignore_errors=True)


# 4. The real thing: a motorway, a ramp drawn 3 m beside it, a road bridging it and one under it in a tunnel.
netconvert = shutil.which("netconvert")
if not netconvert and os.environ.get("SUMO_HOME"):
    candidate = os.path.join(os.environ["SUMO_HOME"], "bin", "netconvert.exe")
    netconvert = candidate if os.path.isfile(candidate) else None

WAYS = [(1001, "motorway", 2, [1, 2, 3, 4], {}), (1002, "motorway", 2, [4, 5], {}),
        (1003, "motorway_link", 1, [4, 6], {}), (1004, "motorway_link", 1, [7, 2], {}),
        (1005, "motorway_link", 1, [8, 9, 10, 11, 3], {}), (1006, "primary", 1, [12, 8], {}),
        (1007, "primary", 1, [13, 8], {}),
        # a two-way road from the north, over the motorway on a bridge, to the road feeding the ramp
        (2001, "secondary", 1, [20, 21], {"oneway": "no"}),
        (2002, "secondary", 1, [21, 22], {"oneway": "no", "bridge": "yes", "layer": "1"}),
        (2003, "secondary", 1, [22, 12], {"oneway": "no"}),
        # and from its north end east, then south under the motorway in a tunnel (layer -1 by the OSM rule)
        (3001, "tertiary", 1, [20, 30, 31], {"oneway": "no"}),
        (3002, "tertiary", 1, [31, 32], {"oneway": "no", "tunnel": "yes"}),
        (3003, "tertiary", 1, [32, 33], {"oneway": "no"})]
POINTS = {1: (-600, 0), 2: (-200, 0), 3: (250, 0), 4: (450, 0), 5: (650, 0), 6: (600, -120),
          7: (-250, -60), 8: (-150, -120), 9: (0, -50), 10: (100, -3), 11: (200, -3),
          12: (-350, -120), 13: (-150, -250), 20: (-450, 400), 21: (-450, 40), 22: (-450, -40),
          30: (350, 400), 31: (350, 40), 32: (350, -40), 33: (350, -250)}


def write_osm(path):
    lat0, lon0 = 38.99, -76.93
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">']
    for nid, (x, y) in POINTS.items():
        lat, lon = lat0 + y / 111320.0, lon0 + x / (111320.0 * math.cos(math.radians(lat0)))
        lines.append(f'  <node id="{nid}" lat="{lat:.8f}" lon="{lon:.8f}"/>')
    for wid, highway, lanes, refs, extra in WAYS:
        tags = {"highway": highway, "lanes": str(lanes), "oneway": "yes", **extra}
        lines.append(f'  <way id="{wid}">' + "".join(f'<nd ref="{r}"/>' for r in refs)
                     + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()) + "</way>")
    lines.append("</osm>")
    write(path, "\n".join(lines))


if not netconvert or not HAVE_SHAPELY:
    print("netconvert or shapely not found: the real-conversion checks are skipped")
else:
    from sumotoroadrunner.generation.network_fixes import overlaps
    from sumotoroadrunner.generation.opendrive import opendrive_flags

    work = tempfile.mkdtemp(prefix="sumotoroadrunner_test_fixes_real_")
    osm = os.path.join(work, "cp.osm.xml")
    net = os.path.join(work, "cp.net.xml")
    write_osm(osm)
    osm_bytes = open(osm, "rb").read()
    N.run_netconvert(osm, net, netconvert, None, extra_flags=opendrive_flags(net))
    before = overlaps.survey(net)
    merge_before = sum(r["area_m2"] for r in before if r["kind"] == "merge")
    flat_crossing = sum(r["area_m2"] for r in before if r["kind"] == "roads crossing")
    check("as OSM draws it, the ramp's lane lies on the motorway's", merge_before > 50, f"{merge_before:.0f} m2")
    check("and the bridge lies flat on the motorway", flat_crossing > 20, f"{flat_crossing:.0f} m2")

    ok = F.fix_network(osm, net, netconvert, None, [])
    after = overlaps.survey(net)
    merge_after = sum(r["area_m2"] for r in after if r["kind"] == "merge")
    check("the fixes ran to the end", ok is True)
    check("the ramp's lane no longer lies on the motorway's", merge_after < 5, f"{merge_after:.1f} m2")
    check("the bridge and the tunnel no longer touch the motorway: their lanes are apart in height",
          not [r for r in after if r["kind"] == "roads crossing"]
          and sum(r["kind"] == "separated in height" for r in after) >= 2,
          str([r for r in after if r["kind"] in ("roads crossing", "separated in height")][:4]))

    def lane_z(path, way, pick=max):
        """The highest (pick=min: lowest) point of each lane made from the OSM way (netconvert may have
        merged it with the next)."""
        import xml.etree.ElementTree as ET
        found = []
        for e in ET.parse(path).getroot().findall("edge"):
            if e.get("function") == "internal":
                continue
            for ln in e.findall("lane"):
                made_from = {w for p in ln.findall("param") if p.get("key") == "origId" for w in p.get("value").split()}
                if str(way) in made_from:
                    found.append(pick(float(p.split(",")[2]) if p.count(",") == 2 else 0.0
                                      for p in ln.get("shape").split()))
        return found

    bridge_top = max(lane_z(net, 2002), default=0.0)
    motorway_top = max(lane_z(net, 1001), default=0.0)
    tunnel_bottom = min(lane_z(net, 3002, min), default=0.0)
    check("the bridge is raised 5.5 m or more above the motorway it crosses",
          bridge_top - motorway_top >= 5.5, f"bridge {bridge_top:.1f} m, motorway {motorway_top:.1f} m")
    check("the tunnel is lowered 5.5 m or more below the motorway over it",
          motorway_top - tunnel_bottom >= 5.5, f"tunnel {tunnel_bottom:.1f} m, motorway {motorway_top:.1f} m")
    xodr = os.path.join(work, "cp.xodr")
    xodr_text = open(xodr, encoding="utf-8").read() if os.path.isfile(xodr) else ""
    heights = [float(a) for a in re.findall(r'<elevation s="[^"]+" a="([^"]+)"', xodr_text)]
    check("the .xodr written in the same run has the same heights, up and down",
          heights and max(heights) >= 5.5 and min(heights) <= -5.5,
          f"{min(heights, default=0):.1f} to {max(heights, default=0):.1f} m")
    check("the download itself is not touched", open(osm, "rb").read() == osm_bytes)
    fixed = F.fixed_input_paths(net)
    check("the fixed inputs are written beside the network", all(os.path.isfile(p) for p in fixed.values()),
          str({k: os.path.isfile(p) for k, p in fixed.items()}))
    with open(os.path.join(work, "cp.netccfg"), encoding="utf-8") as handle:
        config = handle.read()
    check("the .netccfg names them, so it reproduces the delivered network",
          all(os.path.basename(p) in config for p in fixed.values()), config[:400])
    check("no working folder is left behind", not [d for d in os.listdir(work) if d.startswith("fixes_")],
          str(os.listdir(work)))
    shutil.rmtree(work, ignore_errors=True)

    # A whole build the netconvert way, from a stubbed download: the output folder gets the OSM, the network
    # and its .xodr and nothing else, and the build's work folder goes, also when the build stops (since
    # 2026-11-02; until then a build left 21 files in the output folder).
    from sumotoroadrunner.generation import overpass as OP

    class _Fetched:
        def report_lines(self):
            return []

    def _download(bbox, road_filter, osm_path, cache_dir=None):
        write_osm(osm_path)
        return _Fetched()

    def _refuse(*args, **kwargs):
        raise RuntimeError("the server refused")

    def _work_dirs():
        return {d for d in os.listdir(B.build_work_root()) if d.startswith("build_")}

    area = {"area_mode": "bbox", "label": "Test Area", "bbox": (-76.94, 38.985, -76.92, 38.995)}
    out = tempfile.mkdtemp(prefix="sumotoroadrunner_test_build_")
    before = _work_dirs()
    real_fetch = OP.fetch_osm
    try:
        OP.fetch_osm = _download
        kept = B.build_sumo_from_area(area, out_dir=out, open_gui=False, netconvert_options=["-roadrunner"])
        stem = os.path.basename(kept)[: -len(".net.xml")]
        check("a whole build keeps the OSM, the network and its .xodr in the output folder, and nothing else",
              sorted(os.listdir(out)) == [stem + ".net.xml", stem + ".osm.xml", stem + ".xodr"],
              str(os.listdir(out)))
        check("and leaves no work folder behind", _work_dirs() == before, str(_work_dirs() - before))
        OP.fetch_osm = _refuse
        try:
            B.build_sumo_from_area(area, out_dir=out, open_gui=False, netconvert_options=["-roadrunner"])
            stopped = False
        except RuntimeError:
            stopped = True
        check("a build that stops leaves no work folder either, and nothing in the output folder",
              stopped and _work_dirs() == before and len(os.listdir(out)) == 3,
              f"stopped {stopped}, {_work_dirs() - before}, {os.listdir(out)}")
    finally:
        OP.fetch_osm = real_fetch
        shutil.rmtree(out, ignore_errors=True)

print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
