"""Check that the .xodr's junction paths are drawn the way the SUMO network draws them.

The checks convert a small hand-written junction with the real netconvert - one
run writing the .net.xml and the .xodr, as a build does - and are skipped when
SUMO is not installed. The junction is a cross of a two-lane main road and a
one-lane side road, so netconvert puts lanes side by side in one connecting
road, and a main-road left turn waits inside the junction on a second internal
lane.

What is pinned, and why:

- every SUMO connection becomes one connecting road with one lane, so lanes that
  are not side by side in SUMO are not forced to be in the .xodr;
- the road's reference line is the SUMO internal lane, point by point, with the
  second internal lane of a waiting turn after it, and a laneOffset of half the
  width centres the lane on it: the lane is where SUMO's is, not near it;
- links, lane links and the junction's connections are SUMO's connections, and
  the road names its internal lane in <userData code="sumoId">;
- plain roads, netconvert's header comment and the geo reference are left as
  they were, a second pass changes nothing, and a file that cannot be placed -
  no internal lanes, or a road without its SUMO edge - is not touched.

    python -m tests.test_xodr_paths
"""
import copy
import math
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from sumotoroadrunner.generation import opendrive as O
from sumotoroadrunner.generation import xodr_paths as XP

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


def canonical(element):
    """An element as text, without the whitespace that only indents it."""
    element = copy.deepcopy(element)
    for sub in element.iter():
        if sub.text and not sub.text.strip():
            sub.text = None
        if sub.tail and not sub.tail.strip():
            sub.tail = None
    return ET.tostring(element, encoding="unicode")


def plan_points(road):
    """The points of a road drawn as lines: each geometry's start, and the last one's end."""
    out = []
    for g in road.findall("./planView/geometry"):
        out.append((float(g.get("x")), float(g.get("y"))))
    g = road.findall("./planView/geometry")[-1]
    h, length = float(g.get("hdg")), float(g.get("length"))
    out.append((float(g.get("x")) + length * math.cos(h), float(g.get("y")) + length * math.sin(h)))
    return out


netconvert = shutil.which("netconvert")
if not netconvert and os.environ.get("SUMO_HOME"):
    candidate = os.path.join(os.environ["SUMO_HOME"], "bin", "netconvert.exe")
    netconvert = candidate if os.path.isfile(candidate) else None

work = tempfile.mkdtemp(prefix="sumotoroadrunner_test_xodr_paths_")
if not netconvert:
    print("netconvert not found: the junction path checks are skipped")
else:
    nodes, edges = os.path.join(work, "x.nod.xml"), os.path.join(work, "x.edg.xml")
    with open(nodes, "w", encoding="utf-8") as handle:
        handle.write('<nodes><node id="C" x="0" y="0" type="priority"/><node id="W" x="-200" y="0"/>'
                     '<node id="E" x="200" y="0"/><node id="N" x="0" y="200"/><node id="S" x="0" y="-200"/></nodes>')
    road = '<edge id="{0}" from="{1}" to="{2}" numLanes="{3}" priority="{4}" speed="13.9"/>'
    with open(edges, "w", encoding="utf-8") as handle:
        handle.write("<edges>" + "".join(road.format(*e) for e in (
            ("WC", "W", "C", 2, 3), ("CW", "C", "W", 2, 3), ("EC", "E", "C", 2, 3), ("CE", "C", "E", 2, 3),
            ("NC", "N", "C", 1, 1), ("CN", "C", "N", 1, 1), ("SC", "S", "C", 1, 1), ("CS", "C", "S", 1, 1),
        )) + "</edges>")

    def convert(prefix, *extra):
        net_file = os.path.join(work, f"{prefix}.net.xml")
        done = subprocess.run([netconvert, "--node-files", nodes, "--edge-files", edges, "-o", net_file,
                               "--output.original-names", "true", "--no-turnarounds", "true",
                               *O.opendrive_flags(net_file), *extra],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace")
        return net_file, O.opendrive_paths(net_file)["xodr"], done

    net, xodr, done = convert("x")
    check("one netconvert run writes the cross and its .xodr", done.returncode == 0 and os.path.isfile(xodr),
          done.stderr[-400:])

    lane_count, paths = XP.sumo_paths(net)
    before_root = ET.parse(xodr).getroot()
    before_paths = [r for r in before_root.findall("road") if r.get("junction") != "-1"]
    check("netconvert draws fewer connecting roads than there are connections, lanes side by side",
          0 < len(before_paths) < len(paths), f"{len(before_paths)} roads, {len(paths)} connections")
    two_part = [p for p in paths if p.parts > 1]
    check("a main-road left turn waits inside the junction, on two internal lanes", len(two_part) >= 1,
          str([p.via for p in paths]))

    plain_before = {r.get("id"): canonical(r) for r in before_root.findall("road") if r.get("junction") == "-1"}
    text_before = open(xodr, encoding="utf-8").read()
    head_before = text_before.split("<OpenDRIVE")[0]
    header_before = canonical(before_root.find("header"))
    summary = XP.redraw_junction_paths(xodr, net)
    check("every SUMO connection is drawn", summary.get("redrawn") == len(paths)
          and summary.get("roads_before") == len(before_paths) and summary.get("two_part") == len(two_part),
          str(summary))
    text = open(xodr, encoding="utf-8").read()
    root = ET.fromstring(text[text.index("<OpenDRIVE"):])
    connecting = [r for r in root.findall("road") if r.get("junction") != "-1"]
    check("one connecting road per connection, one lane each",
          len(connecting) == len(paths) and all(len(r.findall("./lanes/laneSection/right/lane")) == 1
                                                for r in connecting), str(len(connecting)))
    road_of = {next(u.get("value") for u in r.findall("userData")): r for r in root.findall("road")}
    junction_links = {(c.get("incomingRoad"), c.get("connectingRoad"), ll.get("from"), ll.get("to"))
                      for j in root.findall("junction") for c in j.findall("connection") for ll in c.findall("laneLink")}
    wrong = []
    for p in paths:
        r = road_of.get(p.via)
        if r is None:
            wrong.append(f"{p.via}: no road")
            continue
        want = [(x, y) for x, y, _ in p.points]
        got = plan_points(r)
        lane = r.find("./lanes/laneSection/right/lane")
        offset = r.find("./lanes/laneOffset")
        pred, succ = r.find("./link/predecessor"), r.find("./link/successor")
        from_id, to_id = -(lane_count[p.frm] - p.from_lane), -(lane_count[p.to] - p.to_lane)
        problems = [
            len(got) != len(want) or any(math.dist(a, b) > 1e-6 for a, b in zip(got, want)),
            r.get("name") != p.internal_edge,
            abs(float(offset.get("a")) - p.width / 2) > 1e-9 or abs(float(lane.find("width").get("a")) - p.width) > 1e-9,
            pred.get("elementId") != road_of[p.frm].get("id") or pred.get("contactPoint") != "end",
            succ.get("elementId") != road_of[p.to].get("id") or succ.get("contactPoint") != "start",
            lane.find("./link/predecessor").get("id") != str(from_id) or lane.find("./link/successor").get("id") != str(to_id),
            (road_of[p.frm].get("id"), r.get("id"), str(from_id), "-1") not in junction_links,
        ]
        if any(problems):
            wrong.append(f"{p.via}: {problems}")
    check("each path lies on its SUMO internal lane, point by point, the lane centred on it",
          not wrong, "; ".join(wrong[:3]))
    turn = road_of[two_part[0].via] if two_part else None
    check("a waiting turn is one road over both internal lanes",
          turn is not None and len(plan_points(turn)) == len(two_part[0].points), str(two_part[:1]))
    check("plain roads are left as they were",
          {r.get("id"): canonical(r) for r in root.findall("road") if r.get("junction") == "-1"} == plain_before)
    check("netconvert's header comment is kept", text.split("<OpenDRIVE")[0] == head_before
          and "generated on" in head_before)
    check("the OpenDRIVE header, geo reference and all, is left as it was",
          canonical(root.find("header")) == header_before)
    # The geo reference of a projected network is CDATA, which the XML parser
    # reads as plain text; writing it back must put the CDATA back.
    geo_file = os.path.join(work, "geo.xodr")
    with open(geo_file, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('<?xml version="1.0" encoding="UTF-8"?>\n<OpenDRIVE>\n    <header revMajor="1" revMinor="4">\n'
                     '        <geoReference><![CDATA[+proj=tmerc +lat_0=0 +x_0=1.5 +units=m <&>]]></geoReference>\n'
                     '    </header>\n</OpenDRIVE>\n')
    XP.write_xodr(geo_file, *XP.read_xodr(geo_file))
    check("a geo reference written back keeps its CDATA, its text unescaped",
          "<geoReference><![CDATA[+proj=tmerc +lat_0=0 +x_0=1.5 +units=m <&>]]></geoReference>"
          in open(geo_file, encoding="utf-8").read(), open(geo_file, encoding="utf-8").read())
    check("the file still counts as one junction with one connecting road per connection",
          O.summarize_opendrive(xodr)["connecting_roads"] == len(paths))
    once = open(xodr, "rb").read()
    XP.redraw_junction_paths(xodr, net)
    check("a second pass changes nothing", open(xodr, "rb").read() == once)
    lines = XP.junction_path_report_lines(summary)
    check("the report counts the paths and the waiting turns",
          f"{len(paths):,}" in lines[0] and f"{len(two_part):,}" in lines[0], "\n".join(lines))

    # Nothing to draw from: a network without internal lanes. netconvert will not
    # write OpenDRIVE for one ("OpenDRIVE export needs internal links
    # computation"), so it is converted on its own and set beside a .xodr.
    bare_net = os.path.join(work, "bare.net.xml")
    subprocess.run([netconvert, "--node-files", nodes, "--edge-files", edges, "-o", bare_net,
                    "--no-internal-links", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bare_xodr = os.path.join(work, "bare.xodr")
    shutil.copyfile(xodr, bare_xodr)
    bare = open(bare_xodr, "rb").read()
    result = XP.redraw_junction_paths(bare_xodr, bare_net) if os.path.isfile(bare_net) else {}
    check("a network without internal lanes leaves the .xodr alone and says why",
          result.get("redrawn") == 0 and "internal lanes" in result.get("reason", "")
          and open(bare_xodr, "rb").read() == bare, str(result))

    # A plain road that has lost its SUMO edge: the paths cannot be placed.
    lost_net, lost_xodr, done = convert("lost")
    lost_text = open(lost_xodr, encoding="utf-8").read().replace('<userData code="sumoId" value="WC"/>', "")
    with open(lost_xodr, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(lost_text)
    result = XP.redraw_junction_paths(lost_xodr, lost_net)
    check("a path whose road cannot be found leaves the file as netconvert wrote it",
          result.get("redrawn") == 0 and "no place" in result.get("reason", "")
          and open(lost_xodr, encoding="utf-8").read() == lost_text, str(result))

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
