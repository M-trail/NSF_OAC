"""Check the OpenDRIVE (.xodr) half SUMOtoRoadRunner adds to every build.

Most checks do not need SUMO: they read the flags the converting
run is given, what finishing the file does and in which order, and how a small
.xodr is counted. The last group converts a tiny hand-written network with the
real netconvert, and is skipped when SUMO is not installed.

What is pinned, and why:

- the .xodr is written by the netconvert run that converts the OSM, beside the
  .net.xml, so the two are one network built once; a second run reading the
  finished .net.xml builds it again, and not quite the same;
- plain roads are drawn straight between their shape's points, as SUMO draws
  them, not rounded into curves;
- finishing the file merges repeated controllers, puts the geo reference right,
  keeps netconvert's own drawing as <prefix>.unfixed.xodr and then draws the
  junction paths on SUMO's internal lanes; a missing .xodr returns None instead
  of raising, because the SUMO network is still the result of the build;
- netconvert writes one OpenDRIVE road per SUMO edge, so a two-way street is
  two roads, and each road keeps the edge it came from in
  <userData code="sumoId" value="..."/>;
- the .xodr's geo reference carries the shift netconvert gave the network's
  x/y, so RoadRunner places the scene where it is and accepts aerial imagery
  of the place.

    python -m tests.test_opendrive
"""
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

from sumotoroadrunner.generation import build as B
from sumotoroadrunner.generation import netconvert as N
from sumotoroadrunner.generation import opendrive as O
from sumotoroadrunner.web import server as W

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


def flag_pairs(cmd):
    """netconvert argv -> {flag: value}, skipping the exe."""
    args = cmd[1:]
    return dict(zip(args[::2], args[1::2]))


# 1. Names. The same prefix as every other file of the build, which is how the
#    browser's file list finds them.
paths = O.opendrive_paths(os.path.join("out", "College_Park_major_roads_2610191200.net.xml"))
check("the .xodr is named off the network's prefix",
      paths["xodr"] == os.path.join("out", "College_Park_major_roads_2610191200.xodr"), str(paths))
check("so is netconvert's own drawing of it",
      paths["unfixed"] == os.path.join("out", "College_Park_major_roads_2610191200.unfixed.xodr"), str(paths))


# 2. The flags, read without running netconvert: the converting run writes both files.
work = tempfile.mkdtemp(prefix="sumotoroadrunner_test_opendrive_")
net = os.path.join(work, "a.net.xml")
flags = O.opendrive_flags(net)
check("the .xodr goes beside the network", flag_pairs(["netconvert"] + flags).get("--opendrive-output")
      == os.path.join(work, "a.xodr"), str(flags))
check("plain roads are drawn straight between their points, as SUMO draws them",
      flag_pairs(["netconvert"] + flags).get("--opendrive-output.straight-threshold") == "360", str(flags))
cmd = N._netconvert_command("netconvert", "a.osm.xml", net, None, extra_flags=flags)
pairs = flag_pairs(cmd)
check("one command writes the SUMO network and the .xodr",
      pairs.get("--output-file") == net and pairs.get("--opendrive-output") == os.path.join(work, "a.xodr"),
      str(pairs))
check("each road keeps its SUMO edge id, through a base flag that is not given twice",
      pairs.get("--output.original-names") == "true" and cmd.count("--output.original-names") == 1, str(cmd))
check("no flag appears twice, which netconvert refuses",
      len([a for a in cmd if a.startswith("--")]) == len({a for a in cmd if a.startswith("--")}), str(cmd))
check("the s-curve stretch of the old second run is gone; it would reshape the SUMO junctions",
      "--junctions.scurve-stretch" not in cmd, str(cmd))


# 3. Finishing the file: nothing to finish is not raising, and the steps run in order.
notices = []
with mock.patch.object(O.ui, "notice", side_effect=notices.append):
    missing = O.finish_opendrive(os.path.join(work, "b.net.xml"))
check("with no .xodr written, finishing returns None instead of raising", missing is None, str(missing))
check("and says the SUMO network was still built", any("SUMO network itself was built" in str(n) for n in notices),
      str(notices))

with open(os.path.join(work, "a.xodr"), "w", encoding="utf-8") as handle:
    handle.write("<OpenDRIVE/>")
order = []


def redraw(xodr, net_file):
    order.append("redraw")
    with open(xodr, "a", encoding="utf-8") as out:
        out.write("<!-- redrawn -->")
    return {"redrawn": 0, "reason": "test"}


with mock.patch.object(O, "merge_duplicate_controllers", side_effect=lambda p: order.append("controllers") or 0), \
        mock.patch.object(O, "fix_geo_reference", side_effect=lambda p, n: order.append("geo") or False), \
        mock.patch.object(O, "redraw_junction_paths", side_effect=redraw), mock.patch.object(O, "print_ui"):
    finished = O.finish_opendrive(net)
unfixed = O.opendrive_paths(net)["unfixed"]
check("finishing returns the .xodr's path", finished == os.path.join(work, "a.xodr"), str(finished))
check("controllers merged, then the geo reference, then the junction paths drawn again",
      order == ["controllers", "geo", "redraw"], str(order))
check("netconvert's drawing is kept, before the junction paths are drawn again",
      os.path.isfile(unfixed) and "redrawn" not in open(unfixed, encoding="utf-8").read())
finish_source = inspect.getsource(O.finish_opendrive)
check("nothing is added that the .net.xml does not have: no merges, bridges or narrowed lanes",
      all(word not in finish_source for word in ("rebuild_merges(", "raise_bridges(", "taper_lane_ends(")))


# 4. Counting a small .xodr. The junction's own <controller> child must not be
#    counted as a second controller.
sample = os.path.join(work, "sample.xodr")
with open(sample, "w", encoding="utf-8") as handle:
    handle.write("""<?xml version="1.0" encoding="UTF-8"?>
<OpenDRIVE>
  <header revMajor="1" revMinor="4"><geoReference><![CDATA[+proj=utm +zone=18 +ellps=WGS84]]></geoReference></header>
  <road id="1" junction="-1"><signals><signal id="s1"/><signal id="s2"/></signals></road>
  <road id="2" junction="-1"/>
  <road id="3" junction="7"/>
  <controller id="c1"><control signalId="s1"/></controller>
  <junction id="7"><connection id="0"/><controller id="c1"/></junction>
</OpenDRIVE>
""")
counts = O.summarize_opendrive(sample)
check("the version is read from the header", counts["version"] == "1.4", str(counts))
check("roads and connecting roads are told apart",
      counts["roads"] == 3 and counts["connecting_roads"] == 1, str(counts))
check("junctions, signals and top-level controllers are counted",
      counts["junctions"] == 1 and counts["signals"] == 2 and counts["controllers"] == 1, str(counts))
check("a geo reference is noticed", counts["geo_reference"] is True, str(counts))
lines = O.opendrive_summary_lines(sample, counts)
check("the summary counts plain roads as one per direction of travel",
      any("Roads" in line and ": 2 (one per direction of travel)" in line for line in lines), "\n".join(lines))


# 4b. A joined traffic light is written once per junction it covers, under one
#     controller id, and RoadRunner refuses the whole file over a repeated id.
#     Laid out the way netconvert writes it: one element per line.
repeated = os.path.join(work, "repeated.xodr")
with open(repeated, "w", encoding="utf-8", newline="\n") as handle:
    handle.write("""<?xml version="1.0" encoding="UTF-8"?>
<OpenDRIVE>
    <road id="1" junction="-1"><signals><signal id="j_1"/><signal id="j_2"/><signal id="k_1"/></signals></road>
    <controller id="joinedS_a_b">
        <control signalId="j_1"/>
        <control signalId="j_2"/>
    </controller>
    <controller id="single">
        <control signalId="k_1"/>
    </controller>
    <controller id="joinedS_a_b">
        <control signalId="j_2"/>
        <control signalId="j_3"/>
    </controller>
</OpenDRIVE>
""")
merged_away = O.merge_duplicate_controllers(repeated)
with open(repeated, encoding="utf-8") as handle:
    after = handle.read()
check("a repeated controller is merged into one", merged_away == 1
      and after.count('<controller id="joinedS_a_b">') == 1, after)
check("the merged controller controls every signal either copy listed, once each",
      all(after.count(f'<control signalId="{s}"/>') == 1 for s in ("j_1", "j_2", "j_3")), after)
check("a controller that was not repeated is left as it was",
      '<controller id="single">\n        <control signalId="k_1"/>\n    </controller>' in after, after)
check("the merged file still parses as XML and counts two controllers",
      O.summarize_opendrive(repeated)["controllers"] == 2)
before_clean = open(sample, "rb").read()
check("a file with no repeated controller is not touched",
      O.merge_duplicate_controllers(sample) == 0 and open(sample, "rb").read() == before_clean)


# 4c. The geo reference: netconvert writes the bare projection, though the
#     network's x/y were shifted by the netOffset; the shift goes into it.
def geo_files(folder, net_offset, proj):
    net_file, xodr_file = os.path.join(folder, "g.net.xml"), os.path.join(folder, "g.xodr")
    with open(net_file, "w", encoding="utf-8") as handle:
        handle.write(f'<net><location netOffset="{net_offset}" convBoundary="0.00,0.00,6544.80,6586.53" '
                     f'origBoundary="-76.978271,38.966638,-76.903348,39.028708" projParameter="{proj}"/></net>')
    with open(xodr_file, "w", encoding="utf-8", newline="") as handle:
        handle.write('<OpenDRIVE>\n    <header revMajor="1" revMinor="4" north="6586.53" south="0.00" '
                     'east="6544.80" west="0.00">\n        <geoReference>\n <![CDATA[\n '
                     f'{proj}\n]]>\n        </geoReference>\n    </header>\n    <road id="1"/>\n</OpenDRIVE>\n')
    return net_file, xodr_file


UTM18 = "+proj=utm +zone=18 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
geo_net, geo_xodr = geo_files(work, "-328636.37,-4315157.31", UTM18)
geo_before = open(geo_xodr, encoding="utf-8").read()
check("a shifted network's geo reference is written with the shift",
      O.fix_geo_reference(geo_xodr, geo_net), geo_xodr)
geo_after = open(geo_xodr, encoding="utf-8").read()
want = ("+proj=tmerc +lat_0=0 +lon_0=-75 +k=0.9996 +x_0=171363.63 +y_0=-4315157.31 "
        "+ellps=WGS84 +datum=WGS84 +units=m +no_defs")
check("as the transverse Mercator its UTM zone is, with the false origin moved", want in geo_after, geo_after)
check("and nothing else in the file changes",
      geo_before.replace(UTM18, want) == geo_after)
check("a second run changes nothing", not O.fix_geo_reference(geo_xodr, geo_net))
try:
    from pyproj import Transformer
    lon, lat = Transformer.from_crs(want, "EPSG:4326", always_xy=True).transform(3272.4, 3293.3)
    lon2, lat2 = Transformer.from_crs(UTM18, "EPSG:4326", always_xy=True).transform(3272.4 + 328636.37,
                                                                                    3293.3 + 4315157.31)
    check("it puts the network where SUMO itself does (College Park, not the equator)",
          abs(lon - lon2) < 1e-9 and abs(lat - lat2) < 1e-9 and abs(lat - 38.9989) < 1e-3, f"{lat}, {lon}")
except ImportError:
    print("pyproj not installed: the geo reference position check is skipped")
check("a southern UTM zone keeps its 10,000 km false northing",
      O._shifted_projection("+proj=utm +zone=52 +south +ellps=WGS84 +units=m", -100.0, -200.0)
      == "+proj=tmerc +lat_0=0 +lon_0=129 +k=0.9996 +x_0=499900.00 +y_0=9999800.00 +ellps=WGS84 +units=m")
plain_net, plain_xodr = geo_files(os.path.join(work), "0.00,0.00", UTM18)
check("a network that was not shifted is left alone", not O.fix_geo_reference(plain_xodr, plain_net))
none_net, none_xodr = geo_files(os.path.join(work), "-1.00,-1.00", "!")
check("and so is one with no projection", not O.fix_geo_reference(none_xodr, none_net))


# 5. Wiring: the build converts once with the .xodr flags, then finishes the file.
source = inspect.getsource(B.build_sumo_from_area)
check("the converting run is given the .xodr flags",
      "extra_flags=bbox_clip_options(bbox) + opendrive_flags(net_path)" in source)
check("the build finishes the .xodr after the network is converted",
      0 < source.index("run_netconvert(") < source.index("finish_opendrive(net_path)"))
check("no second netconvert run reads the finished network", "export_opendrive" not in source)
check("the build keeps the .xodr with the network, and not netconvert's drawing of it",
      'f"{prefix}.xodr"' in source and "OpenDRIVE XODR" in source and "Unfixed OpenDRIVE XODR" not in source)
check("the ramp-merge characteristic is gone from the conversion characteristics",
      "fix_ramp_merges" not in N.NETCONVERT_TOGGLES)
check("the server hands a .xodr over as a download, not as a page",
      W.CONTENT_TYPES.get(".xodr") == "application/octet-stream", str(W.CONTENT_TYPES.get(".xodr")))
with open(os.path.join(os.path.dirname(W.__file__), "static", "app.js"), encoding="utf-8") as handle:
    page = handle.read()
check("the page lists the .xodr with the network, above the other files",
      'ending: ".xodr"' in page and 'ending: ".net.xml"' in page)
check("and names nothing else, since a build keeps nothing else (2026-11-02)",
      'ending: ".unfixed.xodr"' not in page and 'ending: ".folded.xodr"' not in page)


# 6. The real thing, on a network small enough to read by eye: a T junction
#    with three two-way streets of one lane each, converted once into both files.
netconvert = shutil.which("netconvert")
if not netconvert and os.environ.get("SUMO_HOME"):
    candidate = os.path.join(os.environ["SUMO_HOME"], "bin", "netconvert.exe")
    netconvert = candidate if os.path.isfile(candidate) else None

if not netconvert:
    print("netconvert not found: the real-conversion checks are skipped")
else:
    nodes = os.path.join(work, "t.nod.xml")
    edges = os.path.join(work, "t.edg.xml")
    tiny = os.path.join(work, "t.net.xml")
    with open(nodes, "w", encoding="utf-8") as handle:
        handle.write('<nodes><node id="A" x="0" y="0"/><node id="B" x="100" y="0" type="priority"/>'
                     '<node id="C" x="200" y="0"/><node id="D" x="100" y="100"/></nodes>')
    street = '<edge id="{0}" from="{1}" to="{2}" numLanes="1" speed="13.9"/>'
    with open(edges, "w", encoding="utf-8") as handle:
        handle.write("<edges>" + "".join(street.format(*e) for e in (
            ("AB", "A", "B"), ("BA", "B", "A"), ("BC", "B", "C"),
            ("CB", "C", "B"), ("BD", "B", "D"), ("DB", "D", "B"))) + "</edges>")
    built = subprocess.run([netconvert, "--node-files", nodes, "--edge-files", edges, "-o", tiny,
                            "--output.original-names", "true", "--no-turnarounds", "true",
                            *O.opendrive_flags(tiny)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           text=True, encoding="utf-8", errors="replace")
    check("one netconvert run builds the tiny network and its .xodr",
          built.returncode == 0 and os.path.isfile(tiny) and os.path.isfile(O.opendrive_paths(tiny)["xodr"]),
          built.stderr[-400:])
    if os.path.isfile(tiny):
        with mock.patch.object(O, "print_ui"):
            xodr = O.finish_opendrive(tiny)
        check("finishing it returns the .xodr", bool(xodr) and os.path.isfile(xodr), str(xodr))
        check("and keeps netconvert's drawing beside it", os.path.isfile(O.opendrive_paths(tiny)["unfixed"]))
        if xodr:
            counts = O.summarize_opendrive(xodr)
            connections = open(tiny, encoding="utf-8").read().count('<connection from="') - \
                open(tiny, encoding="utf-8").read().count('<connection from=":')
            check("six SUMO edges become six OpenDRIVE roads, one per direction",
                  counts["roads"] - counts["connecting_roads"] == 6, str(counts))
            check("the junction is one OpenDRIVE junction with one connecting road per SUMO connection",
                  counts["junctions"] == 1 and counts["connecting_roads"] == connections, f"{counts}, {connections}")
            with open(xodr, encoding="utf-8") as handle:
                text = handle.read()
            check("every plain road names the SUMO edge it came from",
                  all(f'<userData code="sumoId" value="{edge}"/>' in text
                      for edge in ("AB", "BA", "BC", "CB", "BD", "DB")))
            check("it is OpenDRIVE 1.4", counts["version"] == "1.4", str(counts))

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
