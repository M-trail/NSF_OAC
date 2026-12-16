"""
File: generation/netconvert.py

Purpose:
- The conversion characteristic (since 2026-11-02 only 'roadrunner') and running SUMO netconvert.
"""

from __future__ import annotations

import os
import subprocess

from ..shared import ui
from .progress import spinner


# =========================
# SUMO HELPERS
# =========================

# Always applied when netconvert converts the OSM, which is when the 'roadrunner'
# characteristic is off. RoadRunner's way reads its .xodr with flags of its own
# (generation/roadrunner/convert.py).
#
# Everything here is written with an explicit value rather than as a bare switch.
# netconvert accepts both, but the command line is read back in pairs - see
# tests/test_netconvert_options.py flag_pairs() - and one bare flag would shift
# every pair after it.
NETCONVERT_BASE_OPTION_DETAILS = [
    ("--output.street-names true", "keep OSM street names in the SUMO network"),
    ("--output.original-names true", "keep original OSM way ids where netconvert supports them"),
    ("--osm.turn-lanes true", "read OSM turning arrows and build the connections from them"),
    ("--tls.discard-simple true", "do not raise a traffic light at a node that is only a bend"),
    ("--tls.default-type actuated", "run signals actuated rather than on a fixed cycle"),
    ("--remove-edges.by-vclass tram,rail_urban,subway,cable_car,rail_electric,bicycle,pedestrian",
     "drop edges no road vehicle may use"),
    ("--remove-edges.isolated true", "drop edges left with nothing to connect to"),
    ("--junctions.join true", "merge junctions within 10 m, so a divided intersection becomes one node"),
    ("--tls.guess-signals true", "read signal-like nodes into junction signals"),
    ("--tls.join true", "merge neighbouring signal systems"),
    ("--ramps.guess true", "infer and reshape acceleration and deceleration ramps"),
    ("--roundabouts.guess true", "infer roundabouts that OSM does not represent explicitly"),
    ("--no-turnarounds false", "build a U-turn wherever a road meets its own other direction"),
    ("--geometry.remove true", "drop intermediate shape points and merge the edges they split"),
]

NETCONVERT_BASE_FLAGS = [
    "--output.street-names", "true",
    "--output.original-names", "true",
    "--osm.turn-lanes", "true",
    "--tls.discard-simple", "true",
    "--tls.default-type", "actuated",
    "--remove-edges.by-vclass",
    "tram,rail_urban,subway,cable_car,rail_electric,bicycle,pedestrian",
    "--remove-edges.isolated", "true",
    # Until 2026-11-02 the flags below came from characteristics a request could
    # switch off (join_junctions, guess_signals, guess_ramps, guess_roundabouts,
    # allow_uturns, simplify_geometry). With RoadRunner the default way, they were
    # fixed at what they defaulted to.
    "--junctions.join", "true",  # within 10 m: netconvert's own --junctions.join-dist
    "--tls.guess-signals", "true",
    "--tls.join", "true",
    "--ramps.guess", "true",
    "--roundabouts.guess", "true",  # netconvert's default too; stated so the choice is on record
    # netconvert's default too, and OSM's "allowed unless a restriction says
    # otherwise": a U-turn wherever a road meets its own other direction
    # (Washington DC: 126,201 against 884 no_u_turn relations). U-turns at dead ends
    # only were measured on College Park (1,800 vehicles, Baltimore Avenue shut at
    # 300 s) and changed nothing a reader would see but the network's size.
    "--no-turnarounds", "false",
    "--geometry.remove", "true",
]

# The characteristics of a conversion. `default_on` says which of them a build
# uses when the request asks for nothing in particular. Only these keys are
# accepted; a netconvert flag never arrives as text.
#
# A flag named here must not also appear in NETCONVERT_BASE_FLAGS: netconvert
# refuses a repeated option outright - "A value for the option 'geometry.remove'
# was already set" - so a flag stated twice is a build that does not happen.
NETCONVERT_TOGGLES = {
    "roadrunner": {
        # Not a netconvert flag but the way the build goes (generation/roadrunner/): RoadRunner builds the
        # scene from the OSM and exports it as OpenDRIVE, and the .net.xml is made from that .xodr with the
        # OSM's names, speeds, signals and turn restrictions put back. When it is off, netconvert converts the
        # OSM with NETCONVERT_BASE_FLAGS and fix_for_3d converts again (network_fixes/).
        # Measured on College Park (development checks rr_osm_2610311, rr_osm_replay_2611011): the .net.xml lies
        # on RoadRunner's .xodr, road lane points 99.98 % and junction paths 99.5 % within 5 cm, and SUMO runs
        # replayed in RoadRunner keep their positions within 1.2 cm. It needs RoadRunner and a logged-in
        # Windows session while the build runs.
        "default_on": True,
        "on_flags": [],
        "off_flags": [],
        "on_description": "RoadRunner builds the scene from the OSM and writes the .xodr; the .net.xml is made from "
                          "that .xodr, with OSM names, speeds, signals and turn restrictions put back",
        "off_description": "netconvert converts the OSM with fixed settings, then fix_for_3d converts again; the "
                           ".net.xml and the .xodr come from the same run",
    },
    # Until 2026-11-02 eight more were here. Six set netconvert flags and are fixed
    # in NETCONVERT_BASE_FLAGS at what they defaulted to; fix_for_3d is a step every
    # netconvert build runs; keep_largest_component (--keep-edges.components 1, off
    # by default) is gone. RoadRunner being the default way, they are fixed rather
    # than switchable. An earlier fix_ramp_merges rebuilt merges in the .xodr alone;
    # it made the .xodr a different network from the .net.xml and was removed.
}

# Canonical order, shared by the command line, the summary, and anything that
# records a selection, so one selection always reads the same way.
NETCONVERT_TOGGLE_ORDER = list(NETCONVERT_TOGGLES)

# What a build converts with when the request says nothing about conversion.
NETCONVERT_DEFAULT_OPTIONS = [
    key for key in NETCONVERT_TOGGLE_ORDER if NETCONVERT_TOGGLES[key]["default_on"]
]

# A characteristic can be asked for by name and switched off by name with a
# leading "-". Both forms travel in the same list because that list is already
# threaded through eight call sites, a session field and the memory record; a
# second list beside it would have to be threaded through all of them too.
OFF_PREFIX = "-"


def normalize_netconvert_options(values) -> list[str]:
    """Keep only known characteristic names, deduplicated, in canonical order.

    A name may be written "-key" to mean "switch this one off", which is how a
    form says the user unticked something that is on by default. Both forms are
    kept, in the same canonical order, so that what is recorded in the session
    and in memory reads the same way as what was asked for.
    """
    if not values:
        return []
    wanted = {str(value).strip().lower() for value in values if str(value).strip()}
    out: list[str] = []
    for key in NETCONVERT_TOGGLE_ORDER:
        if key in wanted:
            out.append(key)
        elif OFF_PREFIX + key in wanted:
            out.append(OFF_PREFIX + key)
    return out


def resolve_netconvert_options(values) -> list[str]:
    """The characteristics a build actually converts with.

    The default set, plus anything asked for by name, minus anything written
    with a leading "-".

    An empty list means the defaults, so it can never silently switch a default
    off - which is why a form that wants something off has to say "-key" rather
    than merely leave it out.
    """
    asked = normalize_netconvert_options(values)
    wanted = set(NETCONVERT_DEFAULT_OPTIONS)
    for key in asked:
        if key.startswith(OFF_PREFIX):
            wanted.discard(key[len(OFF_PREFIX):])
        else:
            wanted.add(key)
    return [key for key in NETCONVERT_TOGGLE_ORDER if key in wanted]


def netconvert_sidecar_paths(net_path: str) -> dict[str, str]:
    """The files netconvert writes beside the network, named off the same prefix.

    The prefix is what ties one build's files together: make_output_prefix()
    exists to keep two builds of one area apart, and web/server.py's
    last_build_files() lists a build by globbing it. Bare "netconvert.log" would
    land wherever the program happened to be started from, be overwritten by the very
    next build, and never appear in the browser's file list.
    """
    stem = (net_path[: -len(".net.xml")] if net_path.endswith(".net.xml")
            else os.path.splitext(net_path)[0])
    return {
        "joins": f"{stem}.joins.nod.xml",
        "log": f"{stem}.netconvert.log",
        "config": f"{stem}.netccfg",
    }


def _conversion_policy_lines(selected: list[str]) -> list[str]:
    missing = [key for key in NETCONVERT_DEFAULT_OPTIONS if key not in selected]
    if "roadrunner" in selected:
        return [
            "Conversion policy:",
            "  - RoadRunner builds the scene from the OSM cut to the area and writes <prefix>.xodr;",
            "    netconvert makes <prefix>.net.xml from that .xodr.",
            "  - Names, speeds, priorities, traffic lights and turn restrictions come from the OSM;",
            "    signals run actuated.",
            "  - Kept in the output folder: <prefix>.osm.xml, <prefix>.net.xml and <prefix>.xodr. The scene",
            "    stays in the RoadRunner project; what the build made on its way is deleted with its work folder.",
        ]
    lines = [
        "Conversion policy:",
        "  - netconvert converts the downloaded OSM with the settings above, which are fixed.",
        "  - Signals are read from signal-like OSM nodes and run actuated. None is"
        " invented at a junction OSM says nothing about.",
        "  - Keep street names and original OSM way ids where netconvert supports them.",
        "  - The same run writes the network as OpenDRIVE, <prefix>.xodr: one network, two formats.",
        "  - fix_for_3d converts again, with its fixes put in a copy of the OSM and in netconvert's",
        "    node, edge and connection files.",
        "  - Kept in the output folder: <prefix>.osm.xml, <prefix>.net.xml and <prefix>.xodr. What the",
        "    build made on its way is deleted with its work folder.",
    ]
    if missing:
        lines.append("  - Switched off, which the defaults would have applied: " + ", ".join(missing))
    return lines


def get_sumo_option_summary_lines(netconvert_options: list[str] | None = None) -> list[str]:
    selected = resolve_netconvert_options(netconvert_options)
    lines = ["  Conversion characteristics:"]
    for key in NETCONVERT_TOGGLE_ORDER:
        spec = NETCONVERT_TOGGLES[key]
        is_on = key in selected
        flags = " ".join(spec["on_flags"] if is_on else spec["off_flags"]) or "(no flag)"
        state = "on " if is_on else "off"
        lines.append(f"    [{state}] {key:<22} {flags}")
        lines.append(f"           {spec['on_description'] if is_on else spec['off_description']}")
    if "roadrunner" not in selected:
        # Used by this way alone, and fixed: listed rather than marked on or off.
        lines.append("  netconvert settings:")
        lines += [f"    {option} ({description})" for option, description in NETCONVERT_BASE_OPTION_DETAILS]
    return lines + _conversion_policy_lines(selected)


def _netconvert_command(netconvert: str, osm_path: str, net_path: str,
                        netconvert_options: list[str] | None = None,
                        extra_flags: list[str] | None = None) -> list[str]:
    selected = resolve_netconvert_options(netconvert_options)
    sidecars = netconvert_sidecar_paths(net_path)
    cmd = [
        netconvert,
        "--osm-files", osm_path,
        "--output-file", net_path,
        *NETCONVERT_BASE_FLAGS,
        "--junctions.join-output", sidecars["joins"],
        "--log", sidecars["log"],
    ]
    for key in NETCONVERT_TOGGLE_ORDER:
        spec = NETCONVERT_TOGGLES[key]
        cmd.extend(spec["on_flags"] if key in selected else spec["off_flags"])
    # Flags the build decides for itself, which are not toggles the user can
    # turn off - the area clip is the only one so far. They go last so that a
    # build-level decision wins over a default, and they are separate from
    # netconvert_options because that list holds toggle names rather than
    # flags: a --flag appended to it is resolved away without a word.
    cmd.extend(extra_flags or [])
    # --save-configuration is deliberately not here. This is the command that
    # converts, and netconvert does one or the other: given --save-configuration
    # it writes the configuration and quits, having converted nothing. See
    # run_netconvert.
    return cmd


def run_netconvert(osm_path: str, net_path: str, netconvert: str,
                   netconvert_options: list[str] | None = None,
                   extra_flags: list[str] | None = None) -> None:
    cmd = _netconvert_command(netconvert, osm_path, net_path, netconvert_options,
                              extra_flags)
    with spinner("  - Running SUMO netconvert"):
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           # netconvert's warnings quote OSM street names as
                           # UTF-8. Read in the Windows code page, a Seoul build
                           # that had converted perfectly well died decoding them
                           # (UnicodeDecodeError on byte 0x8f, code page 1252).
                           # opendrive.py reads its netconvert output the same way.
                           text=True, encoding="utf-8", errors="replace",
                           # A spinner is already saying this is running. A
                           # console window appearing over the page to say the
                           # same thing is not progress, it is a distraction.
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # The exit code is not the whole test. netconvert can exit 0 having converted
    # nothing - given --save-configuration it writes its configuration and quits
    # without so much as opening the input, measured - and the code alone let
    # that through as a successful build with no .net.xml. apply_edits() guards
    # the same way, for the same reason.
    if p.returncode != 0 or not os.path.isfile(net_path):
        message = (p.stderr or "").strip()
        if message:
            ui.notice(message[-1000:])
        raise RuntimeError("netconvert failed")

    # A second run, on the identical arguments, to write the configuration that
    # reproduces this build. It has to be second because netconvert either
    # converts or saves, never both; and it has to be after rather than before,
    # so a failed build never leaves behind a configuration describing a network
    # that is not there. It reads no input, so it costs nothing. Measured:
    # re-running the saved configuration reproduces the network byte for byte,
    # and this pass does not truncate the log the conversion wrote.
    config_path = netconvert_sidecar_paths(net_path)["config"]
    saved = subprocess.run(
        cmd + ["--save-configuration", config_path,
               "--save-configuration.relative", "true"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if saved.returncode != 0 or not os.path.isfile(config_path):
        # The network is there; only the record of how it was made is not. That
        # is worth a sentence, not worth throwing a finished build away over.
        ui.notice("netconvert could not write the .netccfg for this build.")
