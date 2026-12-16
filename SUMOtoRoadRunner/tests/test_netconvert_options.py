"""Check the conversion characteristic and the netconvert command without SUMO.

Since 2026-11-02 there is one characteristic, roadrunner, on by default: it
builds the network from RoadRunner's .xodr instead of the command below
(tests/test_roadrunner.py). Switched off, netconvert converts the OSM with
fixed settings - characteristics of their own until then, fixed at what they
defaulted to - so the command is pinned here byte for byte: a silent change
there would quietly stop new builds from matching each other. fix_for_3d runs
after it (tests/test_network_fixes.py).

Two of these checks exist because netconvert exits 0 in ways that are not
success, and both were measured rather than assumed:

- given `--save-configuration`, it writes its configuration and quits without
  converting - without even opening the input - so that flag must never ride on
  the command that converts;
- given the same option twice it refuses outright ("A value for the option
  'geometry.remove' was already set"), so a flag in NETCONVERT_BASE_FLAGS must
  not also appear in a toggle.

    python -m tests.test_netconvert_options
"""
import sys

from tests.module_view import module_group
N = module_group("generation")

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


def flag_pairs(cmd):
    """netconvert argv -> {flag: value}, skipping the exe and the file paths."""
    args = cmd[5:]
    return dict(zip(args[::2], args[1::2]))


# The option set a build converts with when the request asks for nothing more.
DEFAULT_FLAGS = {
    "--output.street-names": "true",
    "--output.original-names": "true",
    "--osm.turn-lanes": "true",
    "--tls.discard-simple": "true",
    "--tls.default-type": "actuated",
    "--remove-edges.by-vclass":
        "tram,rail_urban,subway,cable_car,rail_electric,bicycle,pedestrian",
    "--remove-edges.isolated": "true",
    "--junctions.join-output": "a.joins.nod.xml",
    "--log": "a.netconvert.log",
    "--junctions.join": "true",
    "--tls.guess-signals": "true",
    "--tls.join": "true",
    "--ramps.guess": "true",
    "--roundabouts.guess": "true",
    # Stated rather than left to netconvert's default, which is the same value.
    # A build that says nothing about turnarounds gets 126,201 of them on
    # Washington DC, and this line is where a reader finds out that is a choice.
    "--no-turnarounds": "false",
    "--geometry.remove": "true",
}

default_cmd = N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml")
check("the default command is the conversion this tool now converts with",
      flag_pairs(default_cmd) == DEFAULT_FLAGS,
      f"{flag_pairs(default_cmd)}")

check("--save-configuration never rides on the command that converts",
      "--save-configuration" not in default_cmd)

# netconvert refuses a repeated option, so a flag stated in both places is a
# build that does not happen. Nothing else notices until a real conversion runs.
_base_flags = {flag for flag in N.NETCONVERT_BASE_FLAGS if flag.startswith("--")}
_toggle_flags = {flag
                 for spec in N.NETCONVERT_TOGGLES.values()
                 for flag in spec["on_flags"] + spec["off_flags"]
                 if flag.startswith("--")}
check("no flag is stated both as a base flag and as a characteristic",
      not (_base_flags & _toggle_flags), str(sorted(_base_flags & _toggle_flags)))

# The sidecars share the network's prefix, which is what web/server.py's
# last_build_files() globs and what keeps two builds of one area apart.
_sidecars = N.netconvert_sidecar_paths("/out/Seoul_all_roads_20260101000000.net.xml")
check("netconvert's own files sit under the build prefix",
      _sidecars == {
          "joins": "/out/Seoul_all_roads_20260101000000.joins.nod.xml",
          "log": "/out/Seoul_all_roads_20260101000000.netconvert.log",
          "config": "/out/Seoul_all_roads_20260101000000.netccfg",
      }, str(_sidecars))

check("nothing asked for is the default: roadrunner",
      N.resolve_netconvert_options([]) == N.NETCONVERT_DEFAULT_OPTIONS == ["roadrunner"],
      str(N.resolve_netconvert_options([])))
check("roadrunner is switched off by naming it with a leading '-'",
      N.resolve_netconvert_options(["-roadrunner"]) == [],
      str(N.resolve_netconvert_options(["-roadrunner"])))
# The settings the netconvert way converts with are fixed: nothing a request
# names changes them, the names of the characteristics they once were included.
check("the netconvert command is the same whatever is asked for",
      N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml", ["-roadrunner"]) == default_cmd
      and N._netconvert_command("netconvert", "a.osm.xml", "a.net.xml",
                                ["-join_junctions", "-guess_roundabouts", "keep_largest_component"])
      == default_cmd)

check("unknown and retired names never reach the build",
      N.normalize_netconvert_options(["join_junctions", "-allow_uturns", "roadrunner", "--config", "rm -rf", ""])
      == ["roadrunner"])

check("a preset road subset is named by its key",
      N.road_output_slug(N.ROAD_PROFILES["major_roads"]["label"]) == "major_roads")
check("an explicit road subset is named by its base classes",
      N.road_output_slug("motorway|trunk") == "motorway_trunk",
      N.road_output_slug("motorway|trunk"))
check("a build with no road subset still gets a name",
      N.road_output_slug("") == "road")

area = "College Park, Prince George's County, Maryland, United States"
first = N.make_output_prefix(area, N.ROAD_PROFILES["major_roads"]["label"])
second = N.make_output_prefix(area, "motorway|trunk")
check("two road subsets of one area cannot overwrite each other",
      first != second, f"{first} vs {second}")
check("the file name says which road subset it holds",
      first.startswith("College_Park") and "major_roads" in first, first)

# netconvert reads its arguments in the Windows code page. Nominatim put Hangul in
# Seoul Station's English address, the file name carried it, and on code page
# 1252 netconvert stopped with "Could not build output file ...??2..." every time.
seoul = N.make_output_prefix("Seoul Station, 지하2, Sejong-daero, Bongnae-dong 2-ga, Jung-gu, Seoul, 04527, "
                             "South Korea_16093m", N.ROAD_PROFILES["major_roads"]["label"])
check("a file name is ASCII whatever the address is written in",
      seoul.isascii() and seoul.startswith("Seoul_Station_Seoul_16093m_major_roads_"), seoul)
check("an accented name keeps its letters", N.safe_name("Montréal, Québec") == "Montreal_Quebec",
      N.safe_name("Montréal, Québec"))
check("a name with no ASCII in it still gets a file name",
      N.make_output_prefix("서울역", "motorway|trunk").startswith("area_motorway_trunk_"),
      N.make_output_prefix("서울역", "motorway|trunk"))

# The name keeps the place and where it is, not the whole address. Nominatim's
# White House label is 110 characters before the road subset and the time, and
# put the longest file a build makes over Windows' path limit in a folder only a
# little deeper than the release's.
SHORTENED = [
    ("College Park, Prince George's County, Maryland, United States", "College_Park_Maryland"),
    ("White House, 1600, Pennsylvania Avenue Northwest, Ward 2, Washington, "
     "District of Columbia, 20500, United States_1609m", "White_House_District_of_Columbia_1609m"),
    ("Seoul, South Korea", "Seoul"),
    ("College Park + Greenbelt", "College_Park_Greenbelt"),
    ("College Park, Prince George's County, Maryland, United States + "
     "Greenbelt, Prince George's County, Maryland, United States",
     "College_Park_Maryland_Greenbelt_Maryland"),
    ("bbox_(-77.2, 38.8, -76.9, 39.0)", "bbox_772_388_769_390"),
    ("38.98, -76.94_2000m", "3898_7694_2000m"),
]
for label, expected in SHORTENED:
    check(f"short area name: {label[:40]}", N.short_area_name(label) == expected,
          f"got {N.short_area_name(label)!r}, wanted {expected!r}")

import datetime as _datetime  # noqa: E402
import os  # noqa: E402
import tempfile as _tempfile  # noqa: E402


class _TenFifteen:
    @staticmethod
    def now():
        return _datetime.datetime(2026, 9, 22, 10, 15, 42)


_real_datetime = N.datetime
N.datetime = _TenFifteen
try:
    stamped = N.make_output_prefix(area, N.ROAD_PROFILES["major_roads"]["label"])
    check("the time is the minute, written 2609221015",
          stamped == "College_Park_Maryland_major_roads_2609221015", stamped)
    _folder = _tempfile.mkdtemp(prefix="sumotoroadrunner_names_")
    once = N.make_output_prefix(area, N.ROAD_PROFILES["major_roads"]["label"], out_dir=_folder)
    open(os.path.join(_folder, once + ".net.xml"), "w").close()
    twice = N.make_output_prefix(area, N.ROAD_PROFILES["major_roads"]["label"], out_dir=_folder)
    open(os.path.join(_folder, twice + ".osm.xml"), "w").close()
    thrice = N.make_output_prefix(area, N.ROAD_PROFILES["major_roads"]["label"], out_dir=_folder)
    check("a second build in the same minute does not overwrite the first",
          (once, twice, thrice) == (stamped, stamped + "_2", stamped + "_3"), f"{once} {twice} {thrice}")
    deep = "C:\\" + "\\".join(["a_folder_nested_rather_deep"] * 5)
    long_label = ("White House, 1600, Pennsylvania Avenue Northwest, Ward 2, Washington, "
                  "District of Columbia, 20500, United States_1609m")
    squeezed = N.make_output_prefix(long_label, "motorway|trunk|primary", out_dir=deep)
    check("in a deep folder the longest file a build makes still fits Windows' limit",
          len(deep) + 1 + len(squeezed) + len(N.LONGEST_DERIVED_NAME) <= N.WINDOWS_PATH_LIMIT,
          f"{len(deep) + 1 + len(squeezed) + len(N.LONGEST_DERIVED_NAME)} characters: {squeezed}")
    check("and it is the area that gives way, not the road subset or the time",
          squeezed.endswith("_motorway_trunk_primary_2609221015")
          and squeezed.startswith("White_House"), squeezed)
finally:
    N.datetime = _real_datetime

print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
