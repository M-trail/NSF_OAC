"""Check the area size guard and the feedback a wrong request gets.

Two things are pinned here. The first is that an area nothing else in the
pipeline would refuse - a continent, a single point, a negative radius - is
refused before the download rather than after it. The second is that a request
that is merely almost right is told what is wrong with it: "no area was
selected" is not a useful answer to a bbox with three numbers in it.

The limit itself is calibrated against measured Nominatim bboxes, so the city
figures below are the ones that decide whether the default is usable at all.

    python -m tests.test_area_guard
"""
import atexit
import sys

from tests.module_view import module_group
N = module_group("generation")
S = module_group("flow")
from sumotoroadrunner.shared import ui
from sumotoroadrunner.shared.memory import clear_all_memory_for_session
from sumotoroadrunner.shared.state import SessionState

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


# --------------------------------------------------------------------------
# Stub the two boundaries a selection turn would otherwise reach.
# --------------------------------------------------------------------------
BUILDS = []


def build_stub(area_spec=None, road_label=None, **kwargs):
    BUILDS.append({"label": (area_spec or {}).get("label", "?"),
                   "bbox": (area_spec or {}).get("bbox"),
                   "netconvert_options": kwargs.get("netconvert_options")})
    return "output/stub.net.xml"


def _loc(name, west, south, span=0.06):
    east, north = west + span, south + span
    return {
        "display_name": name, "class": "boundary", "type": "administrative",
        "lat": str(south + span / 2), "lon": str(west + span / 2),
        "geojson": {"type": "Polygon", "coordinates": [[
            [west, south], [east, south], [east, north], [west, north], [west, south]]]},
    }


PLACES = {
    "college park": [_loc("College Park, Prince George's County, Maryland, United States", -76.95, 38.96)],
    "iad": [_loc("Dulles International Airport, Virginia, United States", -77.46, 38.94)],
}


S.nominatim_search = lambda query, limit=10, **kw: list(PLACES.get((query or "").strip().lower(), []))
S.build_sumo_from_area = build_stub
atexit.register(clear_all_memory_for_session)


def selection_turn(selection):
    """Run one Selection-mode turn and return (lines the user saw, builds)."""
    global BUILDS
    BUILDS = []
    sink = ui.CollectingSink()
    with ui.use_sink(sink):
        S.run_selection_turn(SessionState(open_gui=False), selection)
    return collect(sink), list(BUILDS)


def collect(sink):
    """Block titles as well as block lines: the title is what names the refusal."""
    lines = []
    for event in sink.events:
        if event["type"] == "block":
            lines.append(event["title"])
            lines.extend(line.strip() for line in event["lines"])
        elif event["type"] == "notice":
            lines.append(event["text"].strip())
    return lines


def said(lines, needle):
    return any(needle.lower() in line.lower() for line in lines)


# --------------------------------------------------------------------------
# 1. bbox_area_km2 against known ground truth
# --------------------------------------------------------------------------
# One degree of latitude is ~110.6 km; at the equator one degree of longitude
# is ~111.3 km. A 1x1 degree box there is therefore ~12,300 km2.
equator = N.bbox_area_km2((0.0, 0.0, 1.0, 1.0))
check("a 1x1 degree box at the equator measures about 12,300 km2",
      12_000 < equator < 12_600, f"{equator:,.0f}")

# The same box at 60 degrees north is half as wide on the ground.
high = N.bbox_area_km2((0.0, 60.0, 1.0, 61.0))
check("the same box at 60N is about half as large",
      0.45 < high / equator < 0.55, f"{high:,.0f} vs {equator:,.0f}")

check("an inverted bbox measures the same area as an upright one",
      abs(N.bbox_area_km2((1.0, 1.0, 0.0, 0.0)) - equator) < 1e-6)

# The College Park network in output/ measures 30 km2 by this function.
college_park = N.bbox_area_km2((-76.965938, 38.970632, -76.908932, 39.024855))
check("the College Park build measures about 30 km2",
      28 < college_park < 32, f"{college_park:.1f}")


# --------------------------------------------------------------------------
# 2. The default ceiling has to clear real cities and stop real states
# --------------------------------------------------------------------------
# Measured from Nominatim on 2026-08-31. A city bbox is always larger than the
# city, so these are the numbers that matter rather than published areas.
MEASURED_KM2 = {
    "College Park": 30, "Cambridge MA": 45, "Palo Alto": 245, "Manhattan": 265,
    "Washington DC": 412, "Seoul": 1_117, "Chicago": 1_444, "San Francisco": 2_512,
    "Greater London": 2_622, "Los Angeles": 3_547, "Busan": 4_898,
}
STATE_SIZED_KM2 = {"Maryland": 79_310, "Texas": 1_475_523, "Tokyo (with Ogasawara)": 3_126_552}

too_small = [name for name, km2 in MEASURED_KM2.items() if km2 > N.DEFAULT_MAX_AREA_KM2]
check("the default ceiling clears every measured city", not too_small, f"blocked {too_small}")

leaked = [name for name, km2 in STATE_SIZED_KM2.items() if km2 <= N.DEFAULT_MAX_AREA_KM2]
check("the default ceiling stops state-sized requests", not leaked, f"allowed {leaked}")


# --------------------------------------------------------------------------
# 3. describe_area_size_problem
# --------------------------------------------------------------------------
check("a city-sized bbox is accepted",
      N.describe_area_size_problem({"bbox": (-77.2, 38.8, -76.9, 39.0)}) is None)

continent = N.describe_area_size_problem({"bbox": (-125.0, 25.0, -67.0, 49.0)})
check("a continent-sized bbox is refused", continent is not None)
check("the refusal says how big the area actually was",
      bool(continent) and any("km2" in line for line in continent), str(continent))
check("the refusal names the override",
      bool(continent) and any("SUMOTOROADRUNNER_MAX_AREA_KM2" in line for line in continent), str(continent))

point = N.describe_area_size_problem({"bbox": (-77.0, 38.9, -77.0, 38.9)})
check("a zero-area bbox is refused", point is not None)
check("the zero-area refusal names the override",
      bool(point) and any("SUMOTOROADRUNNER_MIN_AREA_KM2" in line for line in point), str(point))

check("an area spec with no bbox is left alone", N.describe_area_size_problem({}) is None)
check("a place polygon is measured through its bounds",
      N.describe_area_size_problem(
          {"polygon": N.bbox_to_polygon((-125.0, 25.0, -67.0, 49.0))}) is not None)


# --------------------------------------------------------------------------
# 4. describe_bbox_problem says which field is wrong
# --------------------------------------------------------------------------
three = S.describe_bbox_problem([-77.2, 38.8, -76.9])
check("three coordinates are reported as three, not as a missing area",
      said(three, "four numbers") and said(three, "3 came through"), str(three))

five = S.describe_bbox_problem([-77.2, 38.8, -76.9, 39.0, 12.0])
check("five coordinates are reported as five", said(five, "5 came through"), str(five))

blank = S.describe_bbox_problem([-77.2, 38.8, "", 39.0])
check("a blank field is named by its position",
      said(blank, "not numbers") and said(blank, "east"), str(blank))

text = S.describe_bbox_problem([-77.2, 38.8, "abc", 39.0])
check("a non-numeric field is quoted back", said(text, "abc"), str(text))

ranged = S.describe_bbox_problem([-77.2, 200.0, -76.9, 39.0])
check("an out-of-range latitude names the field and the range",
      said(ranged, "south") and said(ranged, "-90..90"), str(ranged))

check("every bbox message carries the west south east north hint",
      all(said(msg, "west south east north")
          for msg in (three, five, blank, text, ranged, S.describe_bbox_problem([]))))


# --------------------------------------------------------------------------
# 5. End to end through a Selection turn
# --------------------------------------------------------------------------
lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-77.2, 38.8, -76.9],
                                "road_profile": "major_roads"})
check("a three-number bbox does not build", not builds, str(builds))
check("a three-number bbox is told what is missing", said(lines, "four numbers"), str(lines))

lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-125.0, 25.0, -67.0, 49.0],
                                "road_profile": "all_roads"})
check("a continent does not build", not builds, str(builds))
check("a continent is told it is out of range", said(lines, "over the"), str(lines))

lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-77.0, 38.9, -77.0, 38.9],
                                "road_profile": "major_roads"})
check("a single point does not build", not builds, str(builds))
check("a single point is told it is under the minimum", said(lines, "under the"), str(lines))

lines, builds = selection_turn({"area_mode": "point_radius", "center": "IAD",
                                "radius": "-5 km", "road_profile": "major_roads"})
check("a negative radius does not build", not builds, str(builds))
check("a negative radius is told it must be positive",
      said(lines, "greater than zero"), str(lines))

lines, builds = selection_turn({"area_mode": "point_radius", "center": "IAD",
                                "radius": "5000 km", "road_profile": "major_roads"})
check("a 5000 km radius does not build", not builds, str(builds))
check("a 5000 km radius is told it is out of range", said(lines, "over the"), str(lines))

lines, builds = selection_turn({"area_mode": "point_radius", "center": "",
                                "radius": "10 km", "road_profile": "major_roads"})
check("a missing centre does not build", not builds, str(builds))
check("a missing centre asks for a centre", said(lines, "centre"), str(lines))

lines, builds = selection_turn({"area_mode": "multi_place", "places": ["Seoul"],
                                "road_profile": "major_roads"})
check("one place in a combined area does not build", not builds, str(builds))
check("one place in a combined area says two or more are needed",
      said(lines, "two or more"), str(lines))

# Controls: the guard must not have eaten the ordinary path.
lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-77.2, 38.8, -76.9, 39.0],
                                "road_profile": "major_roads"})
check("a valid bbox still builds", len(builds) == 1, str(builds))

lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-76.9, 39.0, -77.2, 38.8],
                                "road_profile": "major_roads"})
check("west/east given the wrong way round is corrected, not refused",
      len(builds) == 1 and builds[0]["bbox"] == (-77.2, 38.8, -76.9, 39.0), str(builds))

lines, builds = selection_turn({"area_mode": "place", "place": "College Park",
                                "road_profile": "major_roads"})
check("an ordinary place request still builds", len(builds) == 1, str(builds))

lines, builds = selection_turn({"area_mode": "place", "place": "College Park"})
check("no road ticked still asks rather than defaulting",
      not builds and said(lines, "which road type"), str(lines))


# --------------------------------------------------------------------------
# 6. The overrides work
# --------------------------------------------------------------------------
import os

os.environ["SUMOTOROADRUNNER_MAX_AREA_KM2"] = "20000000"
check("raising SUMOTOROADRUNNER_MAX_AREA_KM2 lets a continent through",
      N.describe_area_size_problem({"bbox": (-125.0, 25.0, -67.0, 49.0)}) is None)
del os.environ["SUMOTOROADRUNNER_MAX_AREA_KM2"]

os.environ["SUMOTOROADRUNNER_MAX_AREA_KM2"] = "not-a-number"
check("an unreadable override falls back to the default",
      N.describe_area_size_problem({"bbox": (-125.0, 25.0, -67.0, 49.0)}) is not None)
del os.environ["SUMOTOROADRUNNER_MAX_AREA_KM2"]

check("the guard is back to the default afterwards",
      N.describe_area_size_problem({"bbox": (-77.2, 38.8, -76.9, 39.0)}) is None)



# --------------------------------------------------------------------------
# 7. The guard has to cover every area mode and every path that reaches a
#    build - not just the hand-typed bbox it was written for.
# --------------------------------------------------------------------------
from sumotoroadrunner.shared.state import Mode

# A place whose polygon is 30 degrees on a side: state-sized, however it is asked for.
HUGE = _loc("Hugeland", -100.0, 20.0, span=30.0)
PLACES["hugeland"] = [HUGE]
PLACES["bigton"] = [_loc("Bigton", -70.0, 20.0, span=30.0)]  # adjacent, so the gap check passes

# 7a. Every area mode, through the browser form.
for label, selection in (
    ("place", {"area_mode": "place", "place": "Hugeland", "road_profile": "major_roads"}),
    ("bbox", {"area_mode": "bbox", "bbox": [-125.0, 25.0, -67.0, 49.0], "road_profile": "major_roads"}),
    ("point_radius", {"area_mode": "point_radius", "center": "IAD", "radius": "5000 km",
                      "road_profile": "major_roads"}),
    ("multi_place", {"area_mode": "multi_place", "places": ["Hugeland", "Bigton"],
                     "road_profile": "major_roads"}),
):
    lines, builds = selection_turn(selection)
    check(f"selection mode: an oversized {label} area is refused",
          not builds and said(lines, "Area is out of range"),
          f"builds={builds} lines={lines}")


# 7c. Answering the road question builds from the parked area spec without
#     going through flow_begin_build again, so that path needs its own guard.
def road_answer_turn(area_spec, option):
    """Answer the road question with an option number, as the page's buttons do."""
    global BUILDS
    BUILDS = []
    state = SessionState(open_gui=False)
    state.mode = Mode.AWAITING_ROAD
    state.pending_road_area_spec = area_spec
    state.road_options = list(N.ROAD_PROFILES)
    sink = ui.CollectingSink()
    with ui.use_sink(sink):
        S.run_choice_turn(state, option)
    return collect(sink), list(BUILDS)

CONTINENT = N.make_bbox_area_spec((-125.0, 25.0, -67.0, 49.0), label="continent")
CITY = N.make_bbox_area_spec((-77.2, 38.8, -76.9, 39.0), label="city")

lines, builds = road_answer_turn(CONTINENT, 3)
check("picking a road option cannot build an oversized parked area",
      not builds and said(lines, "Area is out of range"), f"builds={builds} lines={lines}")

lines, builds = road_answer_turn(CITY, 3)
check("a city-sized parked area still builds when the road is answered",
      len(builds) == 1, f"builds={builds} lines={lines}")


# 7d. An oversized area must be refused before the road question is asked, so
#     the user is not made to answer a question about an impossible build.
lines, builds = selection_turn({"area_mode": "bbox", "bbox": [-125.0, 25.0, -67.0, 49.0]})
check("an oversized area is refused instead of being asked about roads",
      not said(lines, "which road type") and said(lines, "Area is out of range"), str(lines))


# 7e. The page reaches the flow through the same two functions, so a guard in
#     the flow is in every path by construction.
import sumotoroadrunner.web.server as W

check("the browser UI runs the flow's own run_selection_turn",
      W.run_selection_turn is S.run_selection_turn)
check("the browser UI runs the flow's own run_choice_turn",
      W.run_choice_turn is S.run_choice_turn)
check("every path reaches one build function, guarded once",
      __import__("inspect").getsource(S.build_network_and_finish).count(
          "describe_area_size_problem") == 1)



# --------------------------------------------------------------------------
# 10. An area that passes the guard can still have nothing drivable in it.
#     The download client raises rather than handing back an empty file, so
#     the friendly message has to be reachable from the exception as well.
# --------------------------------------------------------------------------
check("the no-roads message names what to change",
      "road type" in N.NO_ROADS_FOUND_MESSAGE and "different area" in N.NO_ROADS_FOUND_MESSAGE,
      N.NO_ROADS_FOUND_MESSAGE)
check("the empty-response error is caught by type, not by message text",
      N.OSM_EMPTY_RESPONSE_ERRORS and all(
          isinstance(e, type) and issubclass(e, BaseException) for e in N.OSM_EMPTY_RESPONSE_ERRORS),
      str(N.OSM_EMPTY_RESPONSE_ERRORS))
check("a server failure is told apart from an area with no roads",
      N.OSM_EMPTY_RESPONSE_ERRORS != N.OSM_SERVER_ERRORS,
      f"{N.OSM_EMPTY_RESPONSE_ERRORS} vs {N.OSM_SERVER_ERRORS}")

# The download client has to raise what build.py catches, and the two have to
# stay separable: an empty area and a refused server are answered differently,
# and one except clause swallowing both would put "wait a minute" in front of a
# user whose area simply has no roads in it.
from sumotoroadrunner.generation import overpass as _OP

check("an empty area raises what build.py catches for one",
      any(issubclass(_OP.OverpassEmpty, caught) for caught in N.OSM_EMPTY_RESPONSE_ERRORS))
check("a refused server raises what build.py catches for one",
      any(issubclass(_OP.OverpassError, caught) for caught in N.OSM_SERVER_ERRORS))
check("the two are not the same exception",
      not issubclass(_OP.OverpassEmpty, _OP.OverpassError)
      and not issubclass(_OP.OverpassError, _OP.OverpassEmpty),
      f"{_OP.OverpassEmpty.__mro__[:3]}")

# The query is where a road request becomes a download, and two things about it
# are silently wrong rather than loudly wrong if they slip.
_Q = _OP.road_query((-77.05775, 38.89435, -77.04275, 38.90935),
                    N._make_custom_filter(["residential", "service"]))
check("the road filter reaches the query as written",
      '["highway"~"^(residential|service)$"]' in _Q, _Q)
check("the bbox is reordered to what Overpass wants: south,west,north,east",
      "(38.8943500,-77.0577500,38.9093500,-77.0427500)" in _Q, _Q)
check("the query asks for the turn restrictions netconvert reads",
      'rel(bw.roads)["type"="restriction"]' in _Q, _Q)

# Two of the four ways a download fails arrive as HTTP 200 carrying a
# well-formed but empty document. Passed on, netconvert reads them as
# "No nodes loaded", which reads as a broken area rather than a busy server.
check("a server that ran out of memory is not mistaken for an empty area",
      _OP._remark_of(b'<osm><remark>runtime error: Query ran out of memory'
                     b' in "query" at line 3. It would need at least 726 MB'
                     b'</remark></osm>').startswith("runtime error"))
check("an ordinary response is not mistaken for a failure",
      _OP._remark_of(b'<osm><node id="1" lat="0" lon="0"/></osm>') == "")
check("a remark at the end of a large response is still found",
      _OP._remark_of(b"<osm>" + b'<node id="1"/>' * 50000
                     + b"<remark>runtime error: Query timed out</remark></osm>") != "")

# The area clip. It was passed as a toggle name at first, which
# resolve_netconvert_options() drops without a word - the build ran, the flag
# was not there, and the network was 350 m wider than the box asked for.
_clip = N.bbox_clip_options((-77.05775, 38.89435, -77.04275, 38.90935))
check("the clip is a netconvert flag with its value",
      _clip[:1] == ["--keep-edges.in-geo-boundary"] and len(_clip) == 2, str(_clip))
check("the clip reaches the command line",
      "--keep-edges.in-geo-boundary" in N._netconvert_command(
          "netconvert", "a.osm.xml", "a.net.xml", None, _clip))
check("a build with no bbox asks for no clip", N.bbox_clip_options(None) == [])

# Pillow is imported directly by web/server.py for the preview images, and the
# import sits inside a try, so a missing Pillow degrades silently to serving the
# full-size PNG. It has to be declared in requirements.txt.
_requirements = open("requirements.txt", encoding="utf-8").read().lower()
check("pillow is declared in requirements.txt", "pillow" in _requirements)



# --------------------------------------------------------------------------
# 11. A choice is put to the user once. The browser draws it as buttons from
#     the session state, so the numbered list it would also have printed is
#     marked at the point it is written and skipped there.
# --------------------------------------------------------------------------
def kinds_of(fn, *args, **kwargs):
    sink = ui.CollectingSink()
    with ui.use_sink(sink):
        fn(*args, **kwargs)
    return [(e.get("title"), e.get("kind")) for e in sink.events if e["type"] == "block"]


check("the location question is marked as a question",
      kinds_of(S.show_location_options, [
          {"display_name": "College Park, Maryland", "type": "administrative"},
          {"display_name": "College Park, Georgia", "type": "administrative"},
      ]) == [("Location selection", "question")],
      str(kinds_of(S.show_location_options, [{"display_name": "x"}])))

check("the road question is marked as a question",
      kinds_of(S.ask_for_road, "roads", list(N.ROAD_PROFILES)) == [("Road selection", "question")])

# The blocks that report what was chosen are results, not questions: marking
# those would delete them from the page, and nothing else says what happened.
sink = ui.CollectingSink()
with ui.use_sink(sink):
    S.print_ui("Location selection", ["Selected option 1: College Park, Maryland"])
check("a block reporting the choice stays an ordinary block",
      [e.get("kind") for e in sink.events if e["type"] == "block"] == ["ui"])

# The console (the log, under pythonw) has no buttons, so it keeps the question in full.
import contextlib, io as _io
buf = _io.StringIO()
with contextlib.redirect_stdout(buf):
    with ui.use_sink(ui.TerminalSink()):
        S.show_location_options([{"display_name": "College Park, Maryland", "type": "administrative"}])
printed = buf.getvalue()
check("the console still prints the numbered list",
      "1) College Park, Maryland" in printed and "Choose one" in printed, repr(printed[:200]))

check("the page skips exactly the question kind",
      'event.kind === "question"' in open("sumotoroadrunner/web/static/app.js", encoding="utf-8").read())



# --------------------------------------------------------------------------
# 13. A road class brings its slip roads with it, however the class is named,
#     so the same request always produces the same network.
# --------------------------------------------------------------------------
LINKED = ["motorway", "trunk", "primary", "secondary", "tertiary"]
UNLINKED = ["residential", "service", "living_street", "unclassified"]

for base in LINKED:
    check(f"{base} brings {base}_link",
          N.with_link_classes([base]) == [base, base + "_link"],
          str(N.with_link_classes([base])))

for base in UNLINKED:
    check(f"{base} has no link class and is left alone",
          N.with_link_classes([base]) == [base], str(N.with_link_classes([base])))

check("a link class asked for on its own is left alone",
      N.with_link_classes(["motorway_link"]) == ["motorway_link"])
check("a class already paired with its link is unchanged",
      N.with_link_classes(["primary", "primary_link"]) == ["primary", "primary_link"])
check("each link sits next to the class it belongs to",
      N.with_link_classes(["motorway", "trunk"])
      == ["motorway", "motorway_link", "trunk", "trunk_link"],
      str(N.with_link_classes(["motorway", "trunk"])))
check("every class this tool converts is covered",
      set(LINKED) | set(UNLINKED) | {b + "_link" for b in LINKED} == N.SAFE_HIGHWAY_SET,
      str(N.SAFE_HIGHWAY_SET))

# Through the resolver, which is what actually reaches netconvert.
for text, wanted in [
    ("motorway only", "motorway|motorway_link"),
    ("motorway", "motorway|motorway_link"),
    ("trunk roads", "trunk|trunk_link"),
    ("primary", "primary|primary_link"),
    ("residential", "residential"),
]:
    got = N.resolve_road_request(text)
    check(f"{text!r} resolves to {wanted}", got.get("label") == wanted, str(got.get("label")))

# The same through the field the browser form fills in.
got = N.resolve_road_request(None, road_highways=["motorway"])
check("the form's road_highways get the link class too",
      got.get("label") == "motorway|motorway_link", str(got.get("label")))

# And into the OSM filter itself.
check("the link class reaches the OSM filter",
      N.resolve_road_request("motorway only")["custom_filter"]
      == '["highway"~"^(motorway|motorway_link)$"]',
      N.resolve_road_request("motorway only")["custom_filter"])

# Two classes that together make a named preset are named as one.
check("motorway and trunk are recognised as the highway_only preset",
      N.resolve_road_request("motorway and trunk").get("key") == "highway_only",
      str(N.resolve_road_request("motorway and trunk").get("key")))

# The presets already carried their link classes and must not have moved.
for key in N.ROAD_PROFILES:
    spec = N.ROAD_PROFILES[key]
    check(f"the {key} preset is unchanged by the rule",
          N.with_link_classes(spec["highways"]) == list(spec["highways"]),
          str(N.with_link_classes(spec["highways"])))


print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
