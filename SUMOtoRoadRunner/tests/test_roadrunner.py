"""Check the 'roadrunner' way of building without RoadRunner: the OSM cut to the area, roads under 1 m
folded into their junctions, and the SUMO network made from an .xodr with the .xodr's lanes and connections.

The .xodr is hand-written in RoadRunner's manner: a straight road A, junction 1, a road T of 1 cm, junction 2,
road B, one right lane all along, each junction with one connecting road. RoadRunner's OSM import leaves such
roads (31 in College Park), and netconvert stretched their lanes across the junction, up to 12.7 m. The
netconvert checks run the real netconvert and are skipped when SUMO is not installed.

What is pinned, and why:

- the OSM cut keeps a road crossing the edge up to one node beyond it, drops what lies wholly outside, keeps ids
  and tags, and drops a turn restriction that lost a member: RoadRunner imports whatever the file holds;
- folding joins the two junctions, removes T and its two connecting roads, and puts one connecting road from A
  to B whose lane runs exactly where the chain ran, with the lane links and the junction connection to match;
- a piece netconvert split off at the very end of a road gets the last MIN_PIECE of the .xodr lane, read from
  the lane's shape when the edge has none: netconvert ignores a shape of no length and drew such a piece along
  the whole road;
- the SUMO network made from it has A's and B's lanes where the .xodr has them (within 1 cm), one connection
  A -> B and none of netconvert's own, and its internal lane on the folded path;
- a junction outline crosses the lanes meeting it only at their own ends (netconvert cuts a lane where it
  last crosses the outline), a joint strip lies across the lanes' own ends where step 3 moved a short road's
  lanes off its line, and lane numbers for netconvert's edge and connection files count every lane of a
  side, a narrow one too (netconvert drops it only after reading them);
- RoadRunner's API command is written the way CmdRoadRunnerApi reads it, and a lane RoadRunner marks as driven
  against its side is counted (netconvert would run it the wrong way);
- fold told which roads folds those and nothing else (apart.py's fold_squeezed);
- keeping roads apart (apart.py) on two straight roads whose lanes lie on each other over a 1 m strip: the
  overlap is measured, a ramp gives way, rule 1 moves its lanes aside in the .xodr, leaving no overlap, and
  carries the move through a short road into the junction path beyond it; step 3 of the build
  (pipeline.keep_apart) leaves the OSM as it is and never asks RoadRunner to build again;
- RoadRunner's merges joined (merges.py): a junction path narrowing to nothing at a pinch keeps its width and runs
  into the nearest full lane of the road it joins, and the merging road's lane with no path gets one into it;
- heights steeper than a road can be (grades.py, step 4): a hump where one road runs straight on into the next,
  either way round, is redrawn on the grade of the records either side of it, and those records stay as they
  were; a change of level squeezed into a few metres of a junction path is spread over more of it, and one no
  curve between the path's fixed ends brings under the limit is left as it is and counted; a file with nothing too steep is left byte for byte;
- SUMO's traffic lights in the .xodr (signals.py, step 10): one signal per approach a light controls, at the end
  of its road where the cars stop, beside the road, facing them, valid for the controlled lanes, naming its SUMO
  program and link indices; one controller per program, named by the junction; lanes driven against the road's
  direction get theirs at s = 0; with no light the file is left alone; the copy netconvert reads has none;
- the saved scene: once step 3, 4 or 10 has changed the .xodr, RoadRunner reads it back (no projection, 1 mm smooth
  fit, its signals, the world projection cleared) and saves it under the build's name, since the scene its OSM
  import saved lacks the changes made in the file; with nothing changed it is not asked;
- a build starts RoadRunner on a new scene before its OSM import, so the import keeps no earlier area's
  projection, and puts the lights in only after the SUMO network is made; it always works in a new RoadRunner
  (api.fresh_start: the one answering on the port told to exit first, one running without its API ended) and
  closes it when it is done, also when a step fails (api.close sends Exit and waits until RoadRunner no longer
  answers).

    python -m tests.test_roadrunner
"""
import math
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

import numpy as np
import pyproj
import shapely

from sumotoroadrunner.generation.roadrunner import api as A
from sumotoroadrunner.generation.roadrunner import apart as AP
from sumotoroadrunner.generation.roadrunner import convert as C
from sumotoroadrunner.generation.roadrunner import fold as F
from sumotoroadrunner.generation.roadrunner import grades as G
from sumotoroadrunner.generation.roadrunner import merges as M
from sumotoroadrunner.generation.roadrunner import pipeline as P
from sumotoroadrunner.generation.roadrunner import signals as SG
from sumotoroadrunner.generation.roadrunner.osm_clip import clip_osm
from sumotoroadrunner.generation.roadrunner.osm_info import speed_of
from sumotoroadrunner.generation.roadrunner.xodr_lanes import cubic, read_lanes, records

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


def road(rid, junction, x, length, pred, succ, lane_pred=None, lane_succ=None, y=0):
    """A straight road eastward from (x, y), one right lane 3.5 m wide."""
    def end(tag, spec):
        if not spec:
            return ""
        contact = f' contactPoint="{spec[2]}"' if len(spec) > 2 else ""
        return f'<{tag} elementType="{spec[0]}" elementId="{spec[1]}"{contact}/>'
    lane_link = ""
    if lane_pred is not None or lane_succ is not None:
        lane_link = ("<link>" + (f'<predecessor id="{lane_pred}"/>' if lane_pred is not None else "")
                     + (f'<successor id="{lane_succ}"/>' if lane_succ is not None else "") + "</link>")
    return (f'<road name="Road {rid}" length="{length}" id="{rid}" junction="{junction}">'
            f'<link>{end("predecessor", pred)}{end("successor", succ)}</link>'
            f'<planView><geometry s="0" x="{x}" y="{y}" hdg="0" length="{length}"><line/></geometry></planView>'
            f'<elevationProfile><elevation s="0" a="0" b="0" c="0" d="0"/></elevationProfile>'
            f'<lanes><laneOffset s="0" a="0" b="0" c="0" d="0"/><laneSection s="0">'
            f'<center><lane id="0" type="none" level="false"/></center>'
            f'<right><lane id="-1" type="driving" level="false">{lane_link}'
            f'<width sOffset="0" a="3.5" b="0" c="0" d="0"/></lane></right></laneSection></lanes></road>')


def junction(jid, connections):
    """A junction whose connections each lead lane -1 of an incoming road into a connecting road."""
    return (f'<junction name="" id="{jid}">' + "".join(
        f'<connection id="{k}" incomingRoad="{a}" connectingRoad="{c}" contactPoint="start">'
        f'<laneLink from="-1" to="-1"/></connection>' for k, (a, c) in enumerate(connections)) + "</junction>")


HEADER = ('<?xml version="1.0" encoding="UTF-8"?><OpenDRIVE>'
          '<header revMajor="1" revMinor="4" name="" version="1"><geoReference><![CDATA[+proj=tmerc +lat_0=38.99 '
          '+lon_0=-76.94 +k=1 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs]]></geoReference></header>')
ROADS = (road("10", "-1", 0, 100, None, ("junction", "1"))
         + road("11", "1", 100, 10, ("road", "10", "end"), ("road", "12", "start"), -1, -1)
         + road("12", "-1", 110, 0.01, ("junction", "1"), ("junction", "2"))
         + road("13", "2", 110.01, 9.99, ("road", "12", "end"), ("road", "14", "start"), -1, -1)
         + road("14", "-1", 120, 100, ("junction", "2"), None))
XODR = HEADER + ROADS + junction("1", [("10", "11")]) + junction("2", [("12", "13")]) + "</OpenDRIVE>"

# The same, plus a road P (16) of 5 m between the two junctions, on to road D (18): once the 1 cm road has
# joined the junctions, P has both ends on one junction and crosses it.
XODR_LOOP = (HEADER + ROADS
             + road("15", "1", 100, 5, ("road", "10", "end"), ("road", "16", "start"), -1, -1)
             + road("16", "-1", 105, 5, ("junction", "1"), ("junction", "2"), y=-5)
             + road("17", "2", 110, 10, ("road", "16", "end"), ("road", "18", "start"), -1, -1, y=-5)
             + road("18", "-1", 120, 100, ("junction", "2"), None, y=-10)
             + junction("1", [("10", "11"), ("10", "15")]) + junction("2", [("12", "13"), ("16", "17")])
             + "</OpenDRIVE>")

work = tempfile.mkdtemp(prefix="sumotoroadrunner_rr_")
source = os.path.join(work, "t.xodr")
with open(source, "w", encoding="utf-8") as handle:
    handle.write(XODR)

# ---- the OSM cut to the area --------------------------------------------------------------------------------
OSM = """<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">
<bounds minlat="0" minlon="0" maxlat="1" maxlon="1"/>
<node id="1" lat="0.5" lon="-0.4"/><node id="2" lat="0.5" lon="-0.2"/><node id="3" lat="0.5" lon="0.2"/>
<node id="4" lat="0.5" lon="0.8"/><node id="5" lat="0.5" lon="1.3"/><node id="6" lat="0.5" lon="1.6"/>
<node id="7" lat="2.0" lon="0.5"/><node id="8" lat="2.1" lon="0.6"/>
<node id="9" lat="0.2" lon="0.2"><tag k="highway" v="traffic_signals"/></node>
<way id="100"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="5"/><nd ref="6"/>
<tag k="highway" v="primary"/><tag k="name" v="Main"/></way>
<way id="101"><nd ref="7"/><nd ref="8"/><tag k="highway" v="primary"/></way>
<way id="102"><nd ref="9"/><nd ref="3"/><tag k="highway" v="secondary"/></way>
<relation id="200"><member type="way" ref="102" role="from"/><member type="node" ref="3" role="via"/>
<member type="way" ref="100" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>
<relation id="201"><member type="way" ref="101" role="from"/><member type="node" ref="3" role="via"/>
<member type="way" ref="100" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_u_turn"/></relation>
</osm>"""
osm_in, osm_out = os.path.join(work, "a.osm.xml"), os.path.join(work, "a.clip.osm")
with open(osm_in, "w", encoding="utf-8") as handle:
    handle.write(OSM)
report = clip_osm(osm_in, osm_out, (0.0, 0.0, 1.0, 1.0))
root = ET.parse(osm_out).getroot()
ways = {w.get("id"): [nd.get("ref") for nd in w.findall("nd")] for w in root.findall("way")}
check("a road crossing the edge is kept to one node beyond it, on both sides",
      ways.get("100") == ["2", "3", "4", "5"], str(ways))
check("a road wholly outside the area goes", "101" not in ways, str(ways))
check("ids and tags are kept", {t.get("k"): t.get("v") for t in root.find("way[@id='100']").findall("tag")}
      == {"highway": "primary", "name": "Main"})
check("nodes no kept road uses go, a signal on a kept road stays",
      {n.get("id") for n in root.findall("node")} == {"2", "3", "4", "5", "9"},
      str(sorted(n.get("id") for n in root.findall("node"))))
check("a turn restriction keeps its members; one that lost its 'from' road goes",
      {r.get("id") for r in root.findall("relation")} == {"200"} and report["relations dropped"] == 1, str(report))

# ---- roads under 1 m folded into their junctions ------------------------------------------------------------
folded = os.path.join(work, "t.folded.xodr")
counts = F.fold(source, folded)
froot = ET.parse(folded).getroot()
roads = {r.get("id"): r for r in froot.findall("road")}
check("the 1 cm road and its two connecting roads go", not ({"11", "12", "13"} & set(roads)), str(sorted(roads)))
check("its two junctions become one, the lower id kept",
      [j.get("id") for j in froot.findall("junction")] == ["1"], str([j.get("id") for j in froot.findall("junction")]))
new = [r for r in roads.values() if r.get("junction") != "-1"]
check("one connecting road takes the path through it", len(new) == 1 and counts["paths through them"] == 1, str(counts))
if new:
    path = new[0]
    pred, succ = path.find("link/predecessor"), path.find("link/successor")
    check("it runs from the road before to the road after",
          (pred.get("elementId"), pred.get("contactPoint"), succ.get("elementId"), succ.get("contactPoint"))
          == ("10", "end", "14", "start"))
    lane = path.find(".//right/lane")
    check("its lane links name the lanes before and after",
          lane.find("link/predecessor").get("id") == "-1" and lane.find("link/successor").get("id") == "-1")
    con = froot.find("junction/connection")
    check("the junction's connection names it",
          (con.get("incomingRoad"), con.get("connectingRoad"), con.find("laneLink").get("from"),
           con.find("laneLink").get("to")) == ("10", path.get("id"), "-1", "-1"))
    centre = {(ln.road, ln.lane_id): ln for ln in read_lanes(folded, step=0.25)}
    pts = centre[(path.get("id"), -1)].xy
    check("its lane lies where the chain's lane lay: from x 100 to 120, 1.75 m right of the line",
          abs(pts[0, 0] - 100) < 1e-6 and abs(pts[-1, 0] - 120) < 1e-6 and np.allclose(pts[:, 1], -1.75, atol=1e-6),
          f"{pts[0]} {pts[-1]}")
check("plain roads are as they were", ET.tostring(roads["10"]) == ET.tostring(ET.fromstring(road(
      "10", "-1", 0, 100, None, ("junction", "1")))))

loop_source, loop_folded = os.path.join(work, "loop.xodr"), os.path.join(work, "loop.folded.xodr")
with open(loop_source, "w", encoding="utf-8") as handle:
    handle.write(XODR_LOOP)
loop_counts = F.fold(loop_source, loop_folded)
loop_roads = {r.get("id"): r for r in ET.parse(loop_folded).getroot().findall("road")}
paths = sorted((r.find("link/predecessor").get("elementId"), r.find("link/successor").get("elementId"))
               for r in loop_roads.values() if r.get("junction") != "-1")
check("a road left with both ends on the joined junction is folded too",
      "16" not in loop_roads and loop_counts["roads with both ends on one junction folded"] == 1, str(loop_counts))
check("and its path becomes one connecting road from the road before to the road after",
      paths == [("10", "14"), ("10", "18")], str(paths))

# ---- a road netconvert split at its very end ------------------------------------------------------------------
# A first-run network in netconvert's manner: road A split where it ends (node 10#1 on its end, as where a lane
# widens from 0 there), so piece #1 is 1 cm long; neither edge has a shape of its own (a straight line).
split_net = os.path.join(work, "split.net.xml")
with open(split_net, "w", encoding="utf-8") as handle:
    handle.write('<net><junction id="10.begin" type="dead_end" x="0" y="0"/>'
                 '<junction id="10#1" type="priority" x="100" y="0"/><junction id="1" type="priority" x="110" y="0"/>'
                 + "".join(f'<edge id="-10#{k}" from="{a}" to="{b}"><lane id="-10#{k}_0" index="0" shape="{shape}">'
                           f'<param key="origId" value="10_-1"/></lane></edge>'
                           for k, a, b, shape in ((0, "10.begin", "10#1", "0,-1.75 100,-1.75"),
                                                  (1, "10#1", "1", "100,-1.75 100.01,-1.75")))
                 + "</net>")
pieces = {eid: np.array([[float(v) for v in p.split(",")[:2]] for p in lanes_["0"].split()])
          for eid, lanes_ in C.lane_shapes(source, split_net).items()}
check(f"a piece split off at the very end of a road gets the last {C.MIN_PIECE} m of its lane, not nothing",
      np.allclose(pieces["-10#1"][[0, -1], 0], [100 - C.MIN_PIECE, 100], atol=0.001)
      and np.allclose(pieces["-10#1"][:, 1], -1.75, atol=0.001), str(pieces["-10#1"]))
check("the piece before it gets the rest of the road",
      np.allclose(pieces["-10#0"][[0, -1], 0], [0, 100], atol=0.001), str(pieces["-10#0"]))

# ---- junction outlines and joint strips that cut no lane short (2026-11-04) ----------------------------------
# netconvert cuts a lane where its centre line last crosses the outline coming from the junction. Road 51's lane
# lies on road 50's (1.25 m apart) and ends 3 m before it: 51's strip lay across 50's centre line at x 97, and
# 50's lane was cut 3 m short there. Now the outline crosses each lane meeting it only at that lane's end.
def outline_crossings(poly, x0, x1, y):
    hits = shapely.LineString([(x0, y), (x1, y)]).intersection(shapely.boundary(poly))
    return sorted(float(q[0]) for q in shapely.get_coordinates(hits))


OUTLINE = (HEADER + road("50", "-1", 0, 100, None, ("junction", "4")) + road("51", "-1", 0, 97, None, ("junction", "4"), y=-1.25)
           + road("52", "4", 100, 10, ("road", "50", "end"), ("road", "54", "start"), -1, -1)
           + road("53", "4", 97, 13, ("road", "51", "end"), ("road", "55", "start"), -1, -1, y=-1.25)
           + road("54", "-1", 110, 50, ("junction", "4"), None) + road("55", "-1", 110, 50, ("junction", "4"), None, y=-1.25)
           + junction("4", [("50", "52"), ("51", "53")]) + "</OpenDRIVE>")
outline_xodr = os.path.join(work, "outline.xodr")
with open(outline_xodr, "w", encoding="utf-8") as handle:
    handle.write(OUTLINE)
outlines, _ = C.junction_shapes(outline_xodr)
cross_50, cross_51 = outline_crossings(outlines["4"], 0, 100, -1.75), outline_crossings(outlines["4"], 0, 97, -3.0)
check("a junction outline crosses the lanes meeting it only at their own ends, where another road's lane lies on "
      "one of them (road 51's strip used to cut road 50's lane 3 m short)",
      cross_50 and min(cross_50) > 99.9 and cross_51 and min(cross_51) > 96.9, f"{cross_50} {cross_51}")

# A road of 2.4 m whose lanes step 3 moved 4.6 to 6.4 m off its line, joined straight on to the next road:
# netconvert puts the node between them on the line, nearer the short road's start than its end. The strip there
# lay across the lane point nearest the node (the far end), 2.4 m long; now it lies across the lanes' own ends.
def offset_road(rid, x, length, pred, succ, a, b):
    xml = road(rid, "-1", x, length, pred, succ, -1 if pred else None, -1 if succ else None)
    return xml.replace('<laneOffset s="0" a="0" b="0" c="0" d="0"/>', f'<laneOffset s="0" a="{a}" b="{b}" c="0" d="0"/>')


JOINED = (HEADER + offset_road("30", 0, 2.4, None, ("road", "31", "start"), -4.6, -0.75)
          + offset_road("31", 2.4, 50, ("road", "30", "end"), None, -6.4, 0) + "</OpenDRIVE>")
joined_xodr, joined_net = os.path.join(work, "joined.xodr"), os.path.join(work, "joined.pass1.net.xml")
with open(joined_xodr, "w", encoding="utf-8") as handle:
    handle.write(JOINED)
with open(joined_net, "w", encoding="utf-8") as handle:
    handle.write('<net><junction id="30.begin" type="dead_end" x="0" y="0"/><junction id="30.31" type="priority" '
                 'x="2.4" y="0"/><junction id="31.end" type="dead_end" x="52.4" y="0"/>'
                 '<edge id="-30" from="30.begin" to="30.31"><lane id="-30_0" index="0" shape="0,-6.35 2.4,-8.15">'
                 '<param key="origId" value="30_-1"/></lane></edge>'
                 '<edge id="-31" from="30.31" to="31.end"><lane id="-31_0" index="0" shape="2.4,-8.15 52.4,-8.15">'
                 '<param key="origId" value="31_-1"/></lane></edge></net>')
strip = C.joint_shapes(joined_xodr, joined_net)["30.31"]
x_lo, y_lo, x_hi, y_hi = strip.bounds
check("the strip where two roads meet lies across the lanes' own ends, 10 cm deep, though the node is on the "
      "road's line 8 m from them", x_hi - x_lo <= 2 * C.JOINT + 0.01 and abs((x_lo + x_hi) / 2 - 2.4) < 0.01
      and abs((y_lo + y_hi) / 2 + 8.15) < 0.05, str(strip.bounds))

# netconvert applies an edge or connection file before it drops the lanes narrower than its least width: road
# 60's outer right lane opens from nothing, so where it is narrow the edge still counts it. Keyed by the network's
# own numbers, the lanes beside it took their neighbours' shapes (Arlington: 3.5 m off).
lane_xml = "".join(f'<lane id="{k}" type="driving" level="false"><width sOffset="0" a="{w}" b="{b}" c="0" d="0"/></lane>'
                   for k, w, b in ((-1, 3.5, 0), (-2, 3.5, 0), (-3, 0, 0.035)))
left_xml = "".join(f'<lane id="{k}" type="driving" level="false"><width sOffset="0" a="3.5" b="0" c="0" d="0"/></lane>'
                   for k in (1, 2))
WIDE = (HEADER + '<road name="Road 60" length="100" id="60" junction="-1"><link/><planView><geometry s="0" x="0" '
        'y="0" hdg="0" length="100"><line/></geometry></planView><elevationProfile><elevation s="0" a="0" b="0" c="0" '
        'd="0"/></elevationProfile><lanes><laneOffset s="0" a="0" b="0" c="0" d="0"/><laneSection s="0"><left>'
        + left_xml + '</left><center><lane id="0" type="none" level="false"/></center><right>' + lane_xml
        + "</right></laneSection></lanes></road></OpenDRIVE>")
wide_xodr, wide_net = os.path.join(work, "wide.xodr"), os.path.join(work, "wide.pass1.net.xml")
with open(wide_xodr, "w", encoding="utf-8") as handle:
    handle.write(WIDE)
with open(wide_net, "w", encoding="utf-8") as handle:
    handle.write('<net><junction id="60.begin" type="dead_end" x="0" y="0"/><junction id="60.end" type="dead_end" '
                 'x="100" y="0"/>'
                 + "".join(f'<edge id="{e}" from="{a}" to="{b}">' + "".join(
                     f'<lane id="{e}_{i}" index="{i}" shape="0,{y} 100,{y}"><param key="origId" value="60_{o}"/></lane>'
                     for i, (o, y) in enumerate(lanes_)) + "</edge>"
                     for e, a, b, lanes_ in (("-60", "60.begin", "60.end", ((-2, -5.25), (-1, -1.75))),
                                             ("60", "60.end", "60.begin", ((2, 5.25), (1, 1.75)))))
                 + "</net>")
order = C.patch_indices(wide_xodr)
keys = {eid: sorted(v) for eid, v in C.lane_shapes(wide_xodr, wide_net).items()}
check("lanes are numbered for netconvert's edge and connection files counting every lane of their side, the "
      "rightmost as driven first, so a lane narrow at the edge still counts",
      order == {("60", -3): 0, ("60", -2): 1, ("60", -1): 2, ("60", 2): 0, ("60", 1): 1}
      and keys == {"-60": ["1", "2"], "60": ["0", "1"]}, f"{order} {keys}")

# ---- the SUMO network made from it ----------------------------------------------------------------------------
try:
    from sumotoroadrunner.shared.paths import get_sumo_paths
    netconvert = get_sumo_paths()[0]
except FileNotFoundError:
    netconvert = None
if netconvert is None:
    print("SUMO not installed: the netconvert checks are skipped")
else:
    shapes, _ = C.junction_shapes(folded)
    nod, pass1 = os.path.join(work, "t.shapes.nod.xml"), os.path.join(work, "t.pass1.net.xml")
    C.write_node_shapes(nod, shapes, 2)
    C.run_netconvert(netconvert, folded, pass1, [nod])
    edg, joints, con_file = (os.path.join(work, n) for n in ("t.lanes.edg.xml", "t.joints.nod.xml", "t.con.xml"))
    C.write_lane_shapes(edg, C.lane_shapes(folded, pass1))
    C.write_node_shapes(joints, C.joint_shapes(folded, pass1), 3)
    text, con_report = C.connection_patch(folded, pass1, set())
    with open(con_file, "w", encoding="utf-8") as handle:
        handle.write(text)
    net_path = os.path.join(work, "t.net.xml")
    C.run_netconvert(netconvert, folded, net_path, [nod, joints], [edg], [con_file])
    net = ET.parse(net_path).getroot()
    lanes = {ln.get("id"): np.array([[float(v) for v in p.split(",")[:2]] for p in ln.get("shape").split()])
             for e in net.findall("edge") for ln in e.findall("lane")}
    plain = {e.get("id"): e for e in net.findall("edge") if e.get("function") != "internal"}
    a = next(lanes[f"{eid}_0"] for eid, e in plain.items() if e.get("id").lstrip("-").startswith("10"))
    b = next(lanes[f"{eid}_0"] for eid, e in plain.items() if e.get("id").lstrip("-").startswith("14"))
    check("A's and B's lanes are where the .xodr has them, ends included (within 1 cm)",
          abs(a[0, 0]) < 0.01 and abs(a[-1, 0] - 100) < 0.01 and abs(b[0, 0] - 120) < 0.01 and abs(b[-1, 0] - 220) < 0.01
          and np.allclose(a[:, 1], -1.75, atol=0.01) and np.allclose(b[:, 1], -1.75, atol=0.01), f"{a} {b}")
    cons = [(c.get("from"), c.get("to")) for c in net.findall("connection") if not c.get("from").startswith(":")]
    check("one connection, A -> B, and none of netconvert's own", len(cons) == 1 and con_report["movements"] == 1,
          f"{cons} {dict(con_report)}")
    internal = [lanes[ln.get("id")] for e in net.findall("edge") if e.get("function") == "internal"
                for ln in e.findall("lane")]
    check("its internal lane runs on the folded path, x 100 to 120",
          len(internal) == 1 and abs(internal[0][0, 0] - 100) < 0.05 and abs(internal[0][-1, 0] - 120) < 0.05
          and np.allclose(internal[0][:, 1], -1.75, atol=0.05), str(internal))

# ---- a road folded because it is named, not because of its length -------------------------------------------
named = os.path.join(work, "loop.named.xodr")
named_counts = F.fold(loop_source, named, only=["16"])
named_roads = {r.get("id") for r in ET.parse(named).getroot().findall("road")}
check("fold told which roads folds those and nothing else: the 5 m road goes, the 1 cm road stays",
      "16" not in named_roads and "12" in named_roads and named_counts["tiny roads folded"] == 1, str(named_counts))

# ---- lanes of two roads kept apart (apart.py) -----------------------------------------------------------------
# Two straight one-lane roads eastward, side by side: M (a primary road) with its line on y = 0 and R (a ramp)
# with its line on y = -2.5. Their 3.5 m lanes lie on each other over a 1 m strip, all 100 m. OSM ways run on the
# two lines, as RoadRunner draws a road on its way.
SIDE = HEADER + road("20", "-1", 0, 100, None, None) + road("21", "-1", 0, 100, None, None, y=-2.5) + "</OpenDRIVE>"
side_xodr = os.path.join(work, "side.xodr")
with open(side_xodr, "w", encoding="utf-8") as handle:
    handle.write(SIDE)
to_ll = pyproj.Transformer.from_crs("+proj=tmerc +lat_0=38.99 +lon_0=-76.94 +k=1 +x_0=0 +y_0=0 +datum=WGS84 +units=m "
                                    "+no_defs", "EPSG:4326", always_xy=True)
side_nodes = {nid: to_ll.transform(x, y) for nid, x, y in (("1", 0, 0), ("2", 100, 0), ("3", 0, -2.5), ("4", 100, -2.5))}
side_osm = os.path.join(work, "side.osm")
with open(side_osm, "w", encoding="utf-8") as handle:
    handle.write('<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">'
                 + "".join(f'<node id="{n}" lat="{lat:.9f}" lon="{lon:.9f}"/>' for n, (lon, lat) in side_nodes.items())
                 + '<way id="300"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/></way>'
                 + '<way id="301"><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary_link"/></way></osm>')
before = AP.overlap_count(side_xodr)
check("the two roads' lanes lie on each other: one pair, 1 m x 100 m",
      before["road pairs"] == 1 and abs(before["m2"] - 100) < 2, str(before))
check("a ramp gives way to any road that is not one; otherwise the lower class does",
      AP.rank("motorway_link") < AP.rank("primary") < AP.rank("motorway") and AP.rank("residential") < AP.rank("secondary"))
check("a move grows and fades by its slope", np.allclose(AP.spread([0, 1, 2, 3, 4], [0, 0, 1, 0, 0], 0.15),
                                                         [0.7, 0.85, 1, 0.85, 0.7]))
check("the pair is what is left for the next rule", AP.overlap_pairs(side_xodr) == {("20", "21")})
# rule 1: the ramp's lanes move sideways in the .xodr, the main road's stay; no overlap is left
shifted = os.path.join(work, "side.shifted.xodr")
shift_report = AP.shift_lanes(side_xodr, side_osm, shifted)
centres = {ln.road: ln for ln in read_lanes(shifted, step=1.0)}
check("rule 1: no lanes of the two roads lie on each other any more", AP.overlap_count(shifted)["road pairs"] == 0,
      str(shift_report))
check(f"rule 1: the ramp's lane moves {1 + AP.SHIFT_MARGIN} m away, the main road's stays",
      np.allclose(centres["21"].xy[:, 1], -4.25 - 1 - AP.SHIFT_MARGIN, atol=0.05)
      and np.allclose(centres["20"].xy[:, 1], -1.75, atol=0.001),
      f"{centres['21'].xy[[0, 50, -1], 1]} {centres['20'].xy[[0, 50, -1], 1]}")
offset_s = [o.get("s") for o in ET.parse(shifted).getroot().find("road[@id='21']").findall("lanes/laneOffset")]
check("rule 1 writes one laneOffset record per s and none at the road's end (RoadRunner drops those with a warning)",
      len(set(offset_s)) == len(offset_s) and all(float(s) < 100 - 1e-6 for s in offset_s),
      str(offset_s))
# The ramp goes on straight into a road of 2 m (22) and then a junction path (23): the move fades along the short
# road (0.15 m a metre) and what is left at its end goes into the path, so the path still starts where its lane
# ends (until 2026-11-04 the move stopped one joint deep and the path stayed 0.9 m off).
CHAIN = (HEADER + road("20", "-1", 0, 100, None, None) + road("21", "-1", 0, 100, None, ("road", "22", "start"), None, -1, y=-2.5)
         + road("22", "-1", 100, 2, ("road", "21", "end"), ("junction", "5"), -1, None, y=-2.5)
         + road("23", "5", 102, 10, ("road", "22", "end"), None, -1, None, y=-2.5)
         + junction("5", [("22", "23")]) + "</OpenDRIVE>")
chain_xodr, chain_shifted = os.path.join(work, "chain.xodr"), os.path.join(work, "chain.shifted.xodr")
with open(chain_xodr, "w", encoding="utf-8") as handle:
    handle.write(CHAIN)
AP.shift_lanes(chain_xodr, side_osm, chain_shifted)
chain = {ln.road: ln for ln in read_lanes(chain_shifted, step=0.5)}
end_22, start_23 = chain["22"].xy[-1], chain["23"].xy[0]
check("rule 1: a move that reaches a short road's far end goes on into the junction path there, which still starts "
      "where the road's lane ends", math.dist(end_22, start_23) < 0.02
      and abs(end_22[1] - (-4.25 - (1 + AP.SHIFT_MARGIN) + 2 * AP.SHIFT_TAPER)) < 0.05, f"{end_22} {start_23}")
# step 3 of the build: rule 1 clears the pair; RoadRunner is never asked to build again and the OSM stays as it is
kept_paths = P.build_paths(os.path.join(work, "kept.net.xml"))
shutil.copyfile(side_xodr, kept_paths["xodr"])
shutil.copyfile(side_osm, kept_paths["clip"])
asked, read_back = [], []
real_scene_from_osm, real_scene_from_xodr = P.api.scene_from_osm, P.api.scene_from_xodr
P.api.scene_from_osm = lambda *a, **k: asked.append(a) or {}
P.api.scene_from_xodr = lambda *a, **k: read_back.append(a) or {"import": 0.0, "save": 0.0}
# a SUMO network with no traffic light, for step 10
no_lights = os.path.join(work, "no_lights.net.xml")
with open(no_lights, "w", encoding="utf-8") as handle:
    handle.write('<?xml version="1.0" encoding="UTF-8"?><net version="1.20"></net>')
try:
    kept = P.keep_apart(kept_paths)
    kept_scene = P.signals_and_scene(kept_paths, "kept", no_lights, changed=bool(kept["first build"]["road pairs"]))
    changed_read_back = list(read_back)
    read_back.clear()
    plain_paths = P.build_paths(os.path.join(work, "plain.net.xml"))
    shutil.copyfile(source, plain_paths["xodr"])
    plain = P.keep_apart(plain_paths)
    plain_grades = G.smooth_grades(plain_paths["xodr"], plain_paths["xodr"])
    plain_scene = P.signals_and_scene(plain_paths, "plain", no_lights,
                                      changed=bool(plain["first build"]["road pairs"] or plain_grades["stretches smoothed"]))
finally:
    P.api.scene_from_osm, P.api.scene_from_xodr = real_scene_from_osm, real_scene_from_xodr
with open(kept_paths["clip"], "rb") as handle, open(side_osm, "rb") as original:
    osm_unchanged = handle.read() == original.read()
check("step 3: rule 1 clears everything; RoadRunner builds no second time, the OSM is not changed, nothing is left",
      not asked and kept["left"]["road pairs"] == 0 and osm_unchanged, str(kept))
check("step 10: the .xodr changed in step 3, so RoadRunner reads the final .xodr back once as the scene, under the "
      "build's name", changed_read_back == [(kept_paths["xodr"], "kept")] and "scene from the .xodr" in kept_scene,
      str(changed_read_back))
check("step 10: no lanes on each other, no height too steep and no traffic light, so the .xodr is RoadRunner's own "
      "export and the saved scene is left alone",
      plain["first build"]["road pairs"] == 0 and plain_grades["stretches"] == 0 and plain_scene["signals"]["signals"] == 0
      and not read_back and "scene from the .xodr" not in plain_scene, f"{plain} {plain_scene} {read_back}")
calls = []
real_call = A.call
A.call = lambda name, fields=None, **k: calls.append(A.command(name, fields)) or {}
try:
    A.scene_from_xodr(kept_paths["xodr"], "kept")
finally:
    A.call = real_call
check("the scene read back: a new scene, the .xodr with no projection, a 1 mm smooth fit and its signals, the world "
      "projection cleared, saved under the build's name",
      len(calls) == 4 and calls[0] == "NewScene()" and "format_name='OpenDRIVE'" in calls[1]
      and "open_drive_settings.projection_mode='PROJECTION_MODE_NO_PROJECTION'" in calls[1]
      and "open_drive_settings.smooth_fit_road_geometry.tolerance.value='0.001'" in calls[1]
      and "open_drive_settings.import_signals.value='true'" in calls[1]
      and calls[2] == "ChangeWorldSettings(clear_world_projection='true')" and calls[3] == "SaveScene(file_path='kept')",
      str(calls))


# ---- RoadRunner's merges joined (merges.py) -------------------------------------------------------------------
# Road 80 (two lanes) ends at junction 8; its lane -1 goes on as path 82, which narrows from 3.5 m to nothing and
# names no lane after it; it ends where road 81 starts its outer lane -2 from nothing (RoadRunner's pinch: College
# Park road 1114 onto road 1548). Road 80's lane -2 has no path at all. Road 81's lane -1 is a full lane.
def lanes_road(rid, junction_id, x, length, pred, succ, right, offset=(0.0, 0.0)):
    """A straight road eastward from (x, 0) with right lanes [(id, width a, width b, predecessor, successor)]."""
    def end(tag, spec):
        if not spec:
            return ""
        contact = f' contactPoint="{spec[2]}"' if len(spec) > 2 else ""
        return f'<{tag} elementType="{spec[0]}" elementId="{spec[1]}"{contact}/>'
    lane_xml = ""
    for lid, wa, wb, lp, ls in right:
        link = ("<link>" + (f'<predecessor id="{lp}"/>' if lp is not None else "")
                + (f'<successor id="{ls}"/>' if ls is not None else "") + "</link>") if lp is not None or ls is not None else ""
        lane_xml += (f'<lane id="{lid}" type="driving" level="false">{link}'
                     f'<width sOffset="0" a="{wa}" b="{wb}" c="0" d="0"/></lane>')
    return (f'<road name="Road {rid}" length="{length}" id="{rid}" junction="{junction_id}">'
            f'<link>{end("predecessor", pred)}{end("successor", succ)}</link>'
            f'<planView><geometry s="0" x="{x}" y="0" hdg="0" length="{length}"><line/></geometry></planView>'
            f'<elevationProfile><elevation s="0" a="0" b="0" c="0" d="0"/></elevationProfile>'
            f'<lanes><laneOffset s="0" a="{offset[0]}" b="{offset[1]}" c="0" d="0"/><laneSection s="0">'
            f'<center><lane id="0" type="none" level="false"/></center><right>{lane_xml}</right></laneSection></lanes></road>')


PINCH = (HEADER + lanes_road("80", "-1", 0, 50, None, ("junction", "8"), [(-1, 3.5, 0, None, None), (-2, 3.5, 0, None, None)])
         + lanes_road("82", "8", 50, 10, ("road", "80", "end"), ("road", "81", "start"), [(-1, 3.5, -0.35, -1, None)],
                      offset=(0.0, -0.35))
         + lanes_road("81", "-1", 60, 70, ("junction", "8"), None, [(-1, 3.5, 0, None, None), (-2, 0.0, 0.05, None, None)])
         + '<junction name="" id="8"><connection id="0" incomingRoad="80" connectingRoad="82" contactPoint="start">'
           '<laneLink from="-1" to="-1"/></connection></junction></OpenDRIVE>')
pinch_xodr, pinch_out = os.path.join(work, "pinch.xodr"), os.path.join(work, "pinch.joined.xodr")
with open(pinch_xodr, "w", encoding="utf-8") as handle:
    handle.write(PINCH)
merge_report = M.join_merges(pinch_xodr, pinch_out)
joined_root = ET.parse(pinch_out).getroot()
joined_lanes = {(ln.road, ln.lane_id): ln for ln in read_lanes(pinch_out, step=0.25)}
p82 = joined_lanes[("82", -1)]
lane82 = joined_root.find("road[@id='82']").find(".//right/lane")
check("a junction path narrowing to nothing at a pinch keeps its full width and runs on into the nearest full lane "
      "of the road it joins, which its lane now names",
      merge_report.get("merges joined") == 1 and np.allclose(p82.width, 3.5)
      and math.dist(p82.xy[-1], joined_lanes[("81", -1)].xy[0]) < 0.01
      and math.dist(p82.xy[0], joined_lanes[("80", -1)].xy[-1]) < 0.01
      and lane82.find("link/successor") is not None and lane82.find("link/successor").get("id") == "-1",
      f"{merge_report} end {p82.xy[-1]} start {p82.xy[0]}")
added = [r for r in joined_root.findall("road") if r.get("junction") == "8" and r.get("id") != "82"]
cons = [(c.get("incomingRoad"), c.get("connectingRoad"), c.find("laneLink").get("from"))
        for c in joined_root.find("junction[@id='8']").findall("connection")]
new_path = joined_lanes.get((added[0].get("id"), -1)) if added else None
check("the merging road's lane with no path gets one, from that lane into the same full lane, with its connection",
      merge_report.get("paths added for lanes with none") == 1 and len(added) == 1 and new_path is not None
      and math.dist(new_path.xy[0], joined_lanes[("80", -2)].xy[-1]) < 0.01
      and math.dist(new_path.xy[-1], joined_lanes[("81", -1)].xy[0]) < 0.01
      and ("80", added[0].get("id"), "-2") in cons, f"{merge_report} {cons}")


# ---- heights steeper than a road can be (grades.py) -----------------------------------------------------------
def graded_road(rid, junction_id, x, length, pred, succ, elevations):
    """road() with its own elevation records [(s, a, b, c, d), ...]."""
    elev = "".join(f'<elevation s="{s}" a="{a}" b="{b}" c="{c}" d="{d}"/>' for s, a, b, c, d in elevations)
    return road(rid, junction_id, x, length, pred, succ).replace(
        '<elevationProfile><elevation s="0" a="0" b="0" c="0" d="0"/></elevationProfile>',
        f'<elevationProfile>{elev}</elevationProfile>')


def heights(path, rid, s):
    found = ET.parse(path).getroot().find(f"road[@id='{rid}']")
    return cubic(records(found.findall("./elevationProfile/elevation"), "sabcd"), np.asarray(s, float))


def record_text(path, rid):
    found = ET.parse(path).getroot().find(f"road[@id='{rid}']")
    return [tuple(e.get(k) for k in "sabcd") for e in found.findall("./elevationProfile/elevation")]


def grades_within(path, limit):
    for found in ET.parse(path).getroot().findall("road"):
        recs = sorted(records(found.findall("./elevationProfile/elevation"), "sabcd"))
        ends = [r[0] for r in recs[1:]] + [float(found.get("length"))]
        if any(G._slope_max(r[1:], end - r[0]) > limit for r, end in zip(recs, ends) if end > r[0]):
            return False
    return True


def on_the_line(t):
    """Where the road should be: a steady -2 % from 10 m."""
    return 10 - 0.02 * np.asarray(t, float)


# RoadRunner's kind of hump: road 40 keeps -2 % until its last 0.3 m jump 1 m; road 41, which it runs straight on
# into, rises to about 46 m and is back on the line 30 m on (College Park road 1339: 89 m)
c41, d41 = np.linalg.solve([[900, 27000], [60, 2700]], [on_the_line(130) - 9.0 - 180, -0.02 - 6])
hump = os.path.join(work, "hump.xodr")
with open(hump, "w", encoding="utf-8") as handle:
    handle.write(HEADER
                 + graded_road("40", "-1", 0, 100, None, ("road", "41", "start"),
                               [(0, 10, -0.02, 0, 0), (99.7, on_the_line(99.7), (9.0 - on_the_line(99.7)) / 0.3, 0, 0)])
                 + graded_road("41", "-1", 100, 40, ("road", "40", "end"), None,
                               [(0, 9.0, 6.0, c41, d41), (30, on_the_line(130), -0.02, 0, 0)])
                 + "</OpenDRIVE>")
hump_out = os.path.join(work, "hump.smoothed.xodr")
hump_report = G.smooth_grades(hump, hump_out)
off_line = max(np.abs(heights(hump_out, "40", np.linspace(99.7, 100, 7)) - on_the_line(np.linspace(99.7, 100, 7))).max(),
               np.abs(heights(hump_out, "41", np.linspace(0, 40, 41)) - on_the_line(100 + np.linspace(0, 40, 41))).max())
check("step 4: a hump where one road runs straight on into the next is redrawn on the grade either side of it, "
      "within 1 mm, and no record is steeper than 30 % after it",
      hump_report["stretches smoothed"] == 1 and hump_report["roads smoothed"] == 2 and off_line < 1e-3
      and grades_within(hump_out, G.GRADE_LIMIT) and not grades_within(hump, G.GRADE_LIMIT),
      f"{hump_report} off the line {off_line:.4f} m")
check("step 4: the records either side of the hump stay as they were",
      record_text(hump_out, "40")[0] == record_text(hump, "40")[0]
      and record_text(hump_out, "41")[1] == record_text(hump, "41")[1])
# the same hump with the second road drawn the other way (its end meets the first road's end)
hump_back = os.path.join(work, "hump_back.xodr")
with open(hump_back, "w", encoding="utf-8") as handle:
    handle.write(HEADER
                 + graded_road("42", "-1", 0, 100, None, ("road", "43", "end"),
                               [(0, 10, -0.02, 0, 0), (99.7, on_the_line(99.7), (9.0 - on_the_line(99.7)) / 0.3, 0, 0)])
                 + graded_road("43", "-1", 140, 40, None, ("road", "42", "end"),
                               [(0, on_the_line(140), 0.02, 0, 0), (10, on_the_line(130), 0.02 + 1 / 30 + 6, -0.2, 0)])
                 + "</OpenDRIVE>")
hump_back_out = os.path.join(work, "hump_back.smoothed.xodr")
back_report = G.smooth_grades(hump_back, hump_back_out)
off_back = np.abs(heights(hump_back_out, "43", np.linspace(10, 40, 31))
                  - on_the_line(140 - np.linspace(10, 40, 31))).max()
check("step 4: the same with the next road drawn the other way round",
      back_report["stretches smoothed"] == 1 and off_back < 1e-3 and grades_within(hump_back_out, G.GRADE_LIMIT),
      f"{back_report} off the line {off_back:.4f} m")
# a change of level squeezed into a junction path: 5 m up within its 10 m, between roads at 0 and 5 m
level = os.path.join(work, "level.xodr")
with open(level, "w", encoding="utf-8") as handle:
    handle.write(HEADER
                 + graded_road("50", "-1", 0, 20, None, ("junction", "5"), [(0, 0, 0, 0, 0)])
                 + graded_road("51", "5", 20, 10, ("road", "50", "end"), ("road", "52", "start"), [(0, 0, 0.5, 0, 0)])
                 + graded_road("52", "-1", 30, 20, ("junction", "5"), None, [(0, 5, 0, 0, 0)])
                 + junction("5", [("50", "51")]) + "</OpenDRIVE>")
level_out = os.path.join(work, "level.out.xodr")
level_report = G.smooth_grades(level, level_out)
with open(level, "rb") as a_file, open(level_out, "rb") as b_file:
    level_same = a_file.read() == b_file.read()
check("step 4: a change of level squeezed into a junction path, whose ends are fixed, is left as it is and counted",
      level_report["stretches"] == 1 and level_report["stretches smoothed"] == 0
      and level_report["level changes left"] == 1 and level_report["largest level change left m"] == 5.0
      and level_same, str(level_report))
# a change of level squeezed into the first 2 m of a 16 m junction path (1.4 m between roads at 0 and 1.4 m; College
# Park's paths 4489 and 4491): too short where it is, so the records after it are taken in and the path is redrawn
# under the limit between its fixed ends (until 2026-11-04 it was left)
squeezed = os.path.join(work, "squeezed.xodr")
with open(squeezed, "w", encoding="utf-8") as handle:
    handle.write(HEADER
                 + graded_road("53", "-1", 0, 20, None, ("junction", "6"), [(0, 0, 0, 0, 0)])
                 + graded_road("54", "6", 20, 16, ("road", "53", "end"), ("road", "55", "start"),
                               [(0, 0, 0, 0, 0), (1, 0, 0.7, 0, 0), (3, 1.4, 0, 0, 0)])
                 + graded_road("55", "-1", 36, 20, ("junction", "6"), None, [(0, 1.4, 0, 0, 0)])
                 + junction("6", [("53", "54")]) + "</OpenDRIVE>")
squeezed_out = os.path.join(work, "squeezed.out.xodr")
squeezed_report = G.smooth_grades(squeezed, squeezed_out)
path_ends = heights(squeezed_out, "54", np.array([0.0, 16.0]))
check("step 4: a change of level squeezed into a few metres of a junction path is spread over more of the path, "
      "under 30 %, its ends kept",
      squeezed_report["stretches smoothed"] == 1 and squeezed_report["stretches widened"] == 1
      and squeezed_report["level changes left"] == 0 and grades_within(squeezed_out, G.GRADE_LIMIT)
      and np.allclose(path_ends, [0.0, 1.4], atol=1e-6), f"{squeezed_report} ends {path_ends}")
flat_out = os.path.join(work, "flat.out.xodr")
flat_report = G.smooth_grades(source, flat_out)
with open(source, "rb") as a_file, open(flat_out, "rb") as b_file:
    flat_same = a_file.read() == b_file.read()
check("step 4: with no height too steep the file is RoadRunner's, byte for byte",
      flat_report["stretches"] == 0 and flat_same, str(flat_report))

# ---- SUMO's traffic lights into the .xodr (signals.py) --------------------------------------------------------
# SUMO's light '1' controls road 10's lane -1 where it meets junction 1 (links 0 and 1)
lights = os.path.join(work, "lights.net.xml")
with open(lights, "w", encoding="utf-8") as handle:
    handle.write('<?xml version="1.0" encoding="UTF-8"?><net version="1.20">'
                 '<edge id="-10" from="a" to="1"><lane id="-10_0" index="0" speed="13.9" length="100" '
                 'shape="0,-1.75 100,-1.75"><param key="origId" value="10_-1"/></lane></edge>'
                 '<edge id="-14" from="2" to="b"><lane id="-14_0" index="0" speed="13.9" length="100" '
                 'shape="120,-1.75 220,-1.75"><param key="origId" value="14_-1"/></lane></edge>'
                 '<tlLogic id="1" type="actuated" programID="0" offset="0"><phase duration="42" state="GG"/></tlLogic>'
                 '<connection from="-10" to="-14" fromLane="0" toLane="0" tl="1" linkIndex="0" dir="s" state="O"/>'
                 '<connection from="-10" to="-14" fromLane="0" toLane="0" tl="1" linkIndex="1" dir="s" state="O"/>'
                 '</net>')
lit = os.path.join(work, "lit.xodr")
lit_report = SG.add_signals(source, lights, lit)
lit_root = ET.parse(lit).getroot()
lit_signal = lit_root.find("road[@id='10']/signals/signal")
tags = [child.tag for child in lit_root]
lit_reference = lit_root.find("road[@id='10']/signals/signalReference")
check("step 10: one signal for the approach the light controls, 0.5 m before road 10's end, 0.5 m outside its right "
      "lane, facing the way the lane runs, type 1000001; the signal valid for lane 0 (RoadRunner drops one valid for "
      "lanes) and a signal reference beside it valid for the lane the light controls",
      lit_report["signals"] == 1 and lit_signal is not None and math.isclose(float(lit_signal.get("s")), 99.5)
      and math.isclose(float(lit_signal.get("t")), -4.0) and lit_signal.get("orientation") == "+"
      and lit_signal.get("type") == "1000001" and lit_signal.get("dynamic") == "yes"
      and lit_signal.get("country") == "OpenDRIVE" and math.isclose(float(lit_signal.get("hOffset")), math.pi)
      and lit_signal.find("validity").attrib == {"fromLane": "0", "toLane": "0"}
      and lit_reference is not None and lit_reference.get("id") == lit_signal.get("id")
      and math.isclose(float(lit_reference.get("s")), 99.5) and lit_reference.get("orientation") == "+"
      and lit_reference.find("validity").attrib == {"fromLane": "-1", "toLane": "-1"},
      f"{lit_report} {ET.tostring(lit_signal, encoding='unicode') if lit_signal is not None else None}")
check("step 10: the signal names its SUMO program and the link indices it shows; one controller per program, before "
      "the junctions, groups it, and the junction it stands at names that controller",
      lit_signal is not None and lit_signal.get("name") == "1"
      and lit_signal.find("userData[@code='sumoTrafficLight']").get("value") == "1"
      and lit_signal.find("userData[@code='sumoLinkIndices']").get("value") == "0 1"
      and tags.count("controller") == 1 and tags.index("controller") < tags.index("junction")
      and lit_root.find("controller/control").get("signalId") == lit_signal.get("id")
      and lit_root.find("junction[@id='1']/controller").get("id") == lit_root.find("controller").get("id"), str(tags))
# a light for traffic driving against its road's direction (lane 1) stands at s = 0, facing the other way
road70 = ('<road name="Road 70" length="50" id="70" junction="-1"><link><predecessor elementType="junction" '
          'elementId="7"/></link><planView><geometry s="0" x="0" y="20" hdg="0" length="50"><line/></geometry>'
          '</planView><elevationProfile><elevation s="0" a="0" b="0" c="0" d="0"/></elevationProfile><lanes>'
          '<laneOffset s="0" a="0" b="0" c="0" d="0"/><laneSection s="0">'
          '<left><lane id="1" type="driving" level="false"><width sOffset="0" a="3" b="0" c="0" d="0"/></lane></left>'
          '<center><lane id="0" type="none" level="false"/></center>'
          '<right><lane id="-1" type="driving" level="false"><width sOffset="0" a="3" b="0" c="0" d="0"/></lane></right>'
          '</laneSection></lanes></road>')
against_light = os.path.join(work, "against_light.xodr")
with open(against_light, "w", encoding="utf-8") as handle:
    handle.write(HEADER + road70 + '<junction name="" id="7"></junction></OpenDRIVE>')
against_net = os.path.join(work, "against_light.net.xml")
with open(against_net, "w", encoding="utf-8") as handle:
    handle.write('<?xml version="1.0" encoding="UTF-8"?><net version="1.20">'
                 '<edge id="70" from="c" to="7"><lane id="70_0" index="0" speed="13.9" length="50" '
                 'shape="50,21.5 0,21.5"><param key="origId" value="70_1"/></lane></edge>'
                 '<tlLogic id="7" type="actuated" programID="0" offset="0"><phase duration="42" state="G"/></tlLogic>'
                 '<connection from="70" to="x" fromLane="0" toLane="0" tl="7" linkIndex="3" dir="s" state="O"/>'
                 '</net>')
against_out = os.path.join(work, "against_light.out.xodr")
SG.add_signals(against_light, against_net, against_out)
against_root = ET.parse(against_out).getroot()
against_signal = against_root.find("road[@id='70']/signals/signal")
against_reference = against_root.find("road[@id='70']/signals/signalReference")
check("step 10: lanes driven against the road's direction get their signal at s = 0.5 on their own side, facing "
      "the other way, its reference valid for their lane, and the junction there names the controller",
      against_signal is not None and math.isclose(float(against_signal.get("s")), 0.5)
      and math.isclose(float(against_signal.get("t")), 3.5) and against_signal.get("orientation") == "-"
      and float(against_signal.get("hOffset")) == 0.0
      and against_reference is not None and against_reference.get("orientation") == "-"
      and against_reference.find("validity").attrib == {"fromLane": "1", "toLane": "1"}
      and against_root.find("junction[@id='7']/controller") is not None,
      ET.tostring(against_signal, encoding="unicode") if against_signal is not None else "none")
dark = os.path.join(work, "dark.xodr")
dark_report = SG.add_signals(source, no_lights, dark)
with open(source, "rb") as a_file, open(dark, "rb") as b_file:
    dark_same = a_file.read() == b_file.read()
check("step 10: with no traffic light in SUMO the file is left as it was, byte for byte",
      dark_report["signals"] == 0 and dark_same, str(dark_report))
stripped = os.path.join(work, "lit.stripped.xodr")
shutil.copyfile(lit, stripped)
removed = SG.strip_signals(stripped)
stripped_root = ET.parse(stripped).getroot()
check("the copy netconvert reads has its signals and controllers taken out (SUMO's lights come from the OSM)",
      removed == 2 and not stripped_root.findall(".//signal") and not stripped_root.findall(".//controller"),
      str(removed))

# a build starts a new RoadRunner on a new scene before its OSM import (the import keeps the open scene's
# projection), smooths the heights, makes the SUMO network, and only then puts its lights into the .xodr; it closes
# its RoadRunner when it is done, also when a step fails
order = []
stubbed = {"fresh_start": P.api.fresh_start, "new_scene": P.api.new_scene, "scene_from_osm": P.api.scene_from_osm,
           "close": P.api.close}
real_parts = (P.keep_apart, P.signals_and_scene, P.net_from_xodr, P.print_ui, G.smooth_grades, P.merges.join_merges)
P.api.fresh_start = lambda *a, **k: order.append("start") or {"told to exit": False, "ended": False}
P.api.new_scene = lambda *a, **k: order.append("new scene")
P.api.scene_from_osm = lambda *a, **k: order.append("OSM import") or {}
P.api.close = lambda *a, **k: order.append("close") or True
P.keep_apart = lambda *a, **k: order.append("keep apart") or {"first build": {"road pairs": 0, "m2": 0},
                                                              "left": {"road pairs": 0, "m2": 0}}
P.merges.join_merges = lambda *a, **k: order.append("merges") or {}
G.smooth_grades = lambda *a, **k: order.append("heights") or dict(flat_report)
P.net_from_xodr = lambda *a, **k: order.append("SUMO network") or {}
P.signals_and_scene = lambda *a, **k: order.append("lights and scene") or {}
P.print_ui = lambda *a, **k: None


def netconvert_fails(*a, **k):
    order.append("SUMO network")
    raise RuntimeError("netconvert failed")


runs = {}
try:
    P.build_with_roadrunner(source, None, os.path.join(work, "order.net.xml"), "netconvert")
    runs["built"] = list(order)
    order.clear()
    P.net_from_xodr = netconvert_fails
    try:
        P.build_with_roadrunner(source, None, os.path.join(work, "order_failed.net.xml"), "netconvert")
        runs["failed"] = "no failure came through"
    except RuntimeError as failure:
        runs["failed"] = (list(order), str(failure))
finally:
    P.api.fresh_start, P.api.new_scene, P.api.scene_from_osm, P.api.close = stubbed.values()
    P.keep_apart, P.signals_and_scene, P.net_from_xodr, P.print_ui, G.smooth_grades, P.merges.join_merges = real_parts
calls = []
A.call = lambda name, fields=None, **k: calls.append(A.command(name, fields)) or {}
try:
    A.new_scene()
finally:
    A.call = real_call
steps = ["start", "new scene", "OSM import", "keep apart", "merges", "heights", "SUMO network", "lights and scene"]
check("a build starts a new RoadRunner on a new scene and imports the OSM, joins the pinched merges after keeping "
      "roads apart; the lights go into the .xodr after the SUMO network, the scene is read back, and its RoadRunner "
      "is closed last", runs.get("built") == steps + ["close"] and calls == ["NewScene()"], f"{runs} {calls}")
check("a build that fails still closes its RoadRunner, and still stops with its failure",
      runs.get("failed") == (steps[:7] + ["close"], "netconvert failed"), str(runs.get("failed")))
# api.fresh_start: with none running a new one is started; the one answering on the port is told to exit and
# waited for; one running without answering (opened without the API) is ended; then a new one is started
real = {"running": A.running, "is_up": A.is_up, "start": A.start, "run": A.subprocess.run, "sleep": A.time.sleep,
        "wait": A.EXIT_WAIT}
seen = {}
try:
    A.time.sleep, A.EXIT_WAIT = (lambda seconds: None), 5.0
    for case, alive, answers in (("none running", [], False), ("one on the port", [True, True, False], True),
                                 ("one without the API", [True, True, False], False)):
        log, states = [], list(alive)
        A.running = lambda: states.pop(0) if states else False
        A.is_up = lambda *a, answering=answers, **k: answering
        A.call = lambda name, fields=None, **k: log.append(name) or {}
        A.subprocess.run = lambda cmd, *a, **k: log.append(" ".join(cmd)) or A.subprocess.CompletedProcess(cmd, 0, "", "")
        A.start = lambda *a, **k: log.append("start") or True
        seen[case] = (A.fresh_start(), log)
finally:
    A.running, A.is_up, A.start, A.subprocess.run, A.time.sleep, A.EXIT_WAIT = real.values()
    A.call = real_call
check("a build's RoadRunner is always a new one: none running, it is started; the one on the port is told to exit "
      "first; one running without its API is ended first",
      seen["none running"] == ({"told to exit": False, "ended": False}, ["start"])
      and seen["one on the port"] == ({"told to exit": True, "ended": False}, ["Exit", "start"])
      and seen["one without the API"] == ({"told to exit": False, "ended": True},
                                          ["taskkill /IM AppRoadRunner.exe /F", "start"]), str(seen))
# api.close: Exit sent to a RoadRunner that answers, then waited for until it no longer does; none answering,
# nothing is sent
answers, calls = [True, True, False], []
real_is_up, real_sleep = A.is_up, A.time.sleep
A.is_up = lambda *a, **k: answers.pop(0) if answers else False
A.call = lambda name, fields=None, **k: calls.append(A.command(name, fields)) or {}
A.time.sleep = lambda seconds: None
try:
    closed = A.close(wait=60)
    sent_then, answers[:] = list(calls), [False]
    none_open = A.close(wait=60)
finally:
    A.is_up, A.call, A.time.sleep = real_is_up, real_call, real_sleep
check("closing RoadRunner sends Exit and waits until it no longer answers; with none answering nothing is sent",
      closed is True and sent_then == ["Exit()"] and none_open is False and calls == ["Exit()"],
      f"{closed} {sent_then} {none_open} {calls}")

# ---- small parts ----------------------------------------------------------------------------------------------
check("a CmdRoadRunnerApi command: values quoted, booleans spelled, back slashes forward",
      A.command("Import", {"file_path": "C:\\a b\\c.osm", "x.value": True}) ==
      "Import(file_path='C:/a b/c.osm' x.value='true')")
try:
    A.command("SaveScene", {"file_path": "it's"})
    check("a value with a quote is refused", False)
except ValueError:
    check("a value with a quote is refused", True)
check("OSM maxspeed read in m/s", math.isclose(speed_of("25 mph"), 11.176) and math.isclose(speed_of("50"), 50 / 3.6)
      and math.isclose(speed_of("30 km/h"), 30 / 3.6) and speed_of("signals") is None and speed_of(None) is None)
against = os.path.join(work, "against.xodr")
with open(against, "w", encoding="utf-8") as handle:
    handle.write(XODR.replace('<lane id="-1" type="driving" level="false">',
                              '<lane id="-1" type="driving" level="false"><userData>'
                              '<vectorLane travelDir="backward"/></userData>', 1))
check("a lane RoadRunner marks as driven against its side is counted",
      P.lanes_against_their_side(source) == 0 and P.lanes_against_their_side(against) == 1)

shutil.rmtree(work, ignore_errors=True)

print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
