# SUMOtoRoadRunner

SUMOtoRoadRunner builds a road network for the SUMO traffic simulator from
OpenStreetMap (OSM) and writes the same network as **ASAM OpenDRIVE (`.xodr`)**
for RoadRunner, from a local web page.

You choose an area and the road classes in a form. The program downloads the
roads from OSM and, by default, has **RoadRunner** build the 3D scene from them
and export the OpenDRIVE file. The SUMO network (`.net.xml`) is then made from
RoadRunner's `.xodr`, with the street names, speed limits, traffic lights and
turn restrictions taken from OSM. The two files describe one network: the same
lanes in the same places, joined the same way, so a SUMO run can be replayed in
RoadRunner as it happened.

A second mode, **Simulation**, takes a network that is already built, gives it
generated traffic, runs it in SUMO, and films the same run in RoadRunner
Scenario. A page then shows SUMO's 2D view and RoadRunner's video side by side.

No language model is involved. The area and roads come from the form, and when
the program has a question (two places share a name, or no road class was
ticked), it shows the options as buttons.

## Requirements

- Windows 10 or 11.
- Python 3.10 or newer. If none is found, the launcher offers to install
  Python 3.12 with `winget`.
- [SUMO](https://eclipse.dev/sumo/), with `SUMO_HOME` set. If SUMO is missing,
  the program tries to install it with `winget` at startup.
- For the RoadRunner build (on by default): MATLAB RoadRunner with a license
  (R2026b was used) and a RoadRunner project. The default project folder is
  `Documents\RoadRunner\SUMOtoRoadRunner`; create it once in RoadRunner with
  **New Project**, or set `SUMOTOROADRUNNER_RR_PROJECT` to an existing project.
  Someone must be logged in to Windows while a build runs, because RoadRunner
  does not start in a disconnected session. MATLAB is not needed.
- For Simulation: RoadRunner Scenario as well.
- An internet connection. Places are searched with
  [Nominatim](https://nominatim.org/) and roads are downloaded from the
  [Overpass API](https://wiki.openstreetmap.org/wiki/Overpass_API). Both are
  shared public services with usage policies. Keep requests modest.

The Python packages are listed in `requirements.txt`, and the launcher
installs them.

> **Warning:** every RoadRunner build starts a fresh RoadRunner. A RoadRunner
> that is already open is closed first, and **anything unsaved in it is lost**.
> Save your work in RoadRunner before you build.

## Install and run

1. Download or clone this folder.
2. Double-click `SUMOtoRoadRunner.bat`.

On first start, the launcher creates `.venv`, installs `requirements.txt`,
checks the Python packages and SUMO, and opens the page at
`http://127.0.0.1:8767`. The server runs without a console window. **Quit** in
the page header stops it, and so does closing the page. Output that would have
gone to a console is written to `temp/sumotoroadrunner_web.log`.

From a terminal in this folder, after the first start:

```powershell
.venv\Scripts\python -m sumotoroadrunner.web
```

It accepts `--port`, `--host`, `--no-browser` and `--log`.

## Using the page

### Generation

1. **Area.** Choose one of four kinds:
   - **one place**: a city, town or district name, with an optional state or
     country to tell places of the same name apart;
   - **two or more places**, comma separated: their areas are joined into one
     network;
   - **point and radius**: a centre (a landmark, an airport code, or
     `latitude, longitude`) and a radius such as `2 km` or `10 miles`;
   - **bounding box**: west, south, east and north in degrees.
2. **Roads.** Tick the OSM road classes (`motorway`, `trunk`, `primary`,
   `secondary`, `tertiary`, `unclassified`, `residential`, `service`,
   `living_street`), or start from a preset button: `all_roads`,
   `default_roads`, `major_roads`, `highway_only` or `local_roads`. A class
   with ramps brings them along:
   `motorway` also selects `motorway_link`, and the same holds for `trunk`,
   `primary`, `secondary` and `tertiary`. If nothing is ticked, the program
   asks.
3. **RoadRunner.** The `roadrunner` box starts ticked. Untick it to build with
   SUMO's netconvert alone (see "Building without RoadRunner").
4. **Build.** Progress is shown step by step. When the build ends, the page
   lists the files with download links.

An area larger than 10,000 km² or smaller than 0.01 km² is refused before
anything is downloaded. A metropolitan area fits; a whole state does not.
Change the limits with `SUMOTOROADRUNNER_MAX_AREA_KM2` and
`SUMOTOROADRUNNER_MIN_AREA_KM2` if a large area is intended.

### Simulation

| Field | Default | Meaning |
| --- | --- | --- |
| Network | the newest build that fits RoadRunner | a build in `output/` with a `.net.xml` and an `.xodr` |
| Vehicles / hour, minutes, seed | 600, 15, 42 | the traffic schedule: one departure every 6 s for 15 minutes |
| From minute, seconds | 5, 120 | the part of the run that RoadRunner films |

**Run** does four things and reports each one:

1. **Schedule.** SUMO's `randomTrips.py` draws trips that mostly start and end
   near the edge of the area, at least 300 m long, routed with `duarouter`.
   The traffic is generated, not observed.
2. **SUMO run.** Every vehicle's position is recorded every 0.1 s, along with
   every traffic light change.
3. **RoadRunner.** A fresh RoadRunner replays the record and films it twice at
   2560 x 1440: `whole.mp4` (the whole network from above at a slant) and
   `close.mp4` (the busiest junction, close up). RoadRunner is closed
   afterwards.
4. **Page.** `view.html` shows SUMO's record on the left and RoadRunner's
   video on the right, with one slider for both.

Each run is saved in `simulations/<network>/<date_time>/`. A RoadRunner scene
and scenario for the network are saved in the RoadRunner project, and the
program adds a behaviour asset, `Behaviors/SUMO_twin.rrbehavior`, to it once.

## What a build produces

Each build keeps three files in `output/`, named after the area, the road
selection and the minute the build started (for example
`College_Park_Maryland_major_roads_2612121015`):

```text
<name>.net.xml   the SUMO network
<name>.xodr      the same network as OpenDRIVE
<name>.osm.xml   the OSM data it was built from, as downloaded
```

With the RoadRunner build, the scene is also saved in the RoadRunner project
under `<name>`. Open that scene to see the network in RoadRunner. If you
import the `.xodr` yourself, choose no projection, a smooth-fit tolerance of
0.001 m and signals on; RoadRunner's defaults move the network into another
projection and redraw the roads.

Working files go into a folder of the build's own under `temp/` and are
deleted when the build ends. Downloaded OSM data is kept in `cache/`, so the
same request is not downloaded twice.

## How the RoadRunner build works

The code is in `sumotoroadrunner/generation/roadrunner/`.

1. **Cut the OSM to the area.** RoadRunner imports everything in the file.
   OSM tags are not changed.
2. **RoadRunner builds the scene** from the OSM in a new scene, through its
   API on port 35707, and exports the `.xodr`.
3. **Overlapping lanes are moved apart in the `.xodr`.** RoadRunner draws each
   road's lanes on its OSM line, so lanes of two roads can lie on each other
   where roads meet at a shallow angle. The road that gives way is shifted
   sideways, and very short roads squeezed between junctions are folded into
   them. Merges that RoadRunner draws as a pinch are joined to the lane they
   merge into.
4. **Grades too steep for a road are smoothed** in the `.xodr`.
5. **netconvert reads the `.xodr`**, with each junction's outline taken from
   the `.xodr`, and every SUMO lane, joint and connection is set from the
   `.xodr` lanes and junction paths.
6. **OSM traffic information is put back:** street names, speed limits,
   priorities, traffic lights and turn restrictions.
7. **The final SUMO network** is written as `<name>.net.xml`.
8. **SUMO's traffic lights are written into the `.xodr`** as signals. When
   any step changed the `.xodr`, RoadRunner reads it back and saves the scene,
   so the saved scene shows the final file.

If any step fails, the build stops and says why, because there is no network
without it.

## Building without RoadRunner

With the `roadrunner` box unticked, SUMO's netconvert converts the OSM with
fixed settings and writes the `.net.xml` and the `.xodr` in the same run.
Then a set of fixes for 3D use (lane counts, ramps, close junctions, divided
roads, bridge and tunnel heights, lane ends and turn restrictions) is applied
to a copy of the OSM and netconvert's files, and the network is converted
again; if a fix fails, the first conversion is kept. Last, the junction paths
of the `.xodr` are redrawn on SUMO's internal lanes, so the two files stay one
network. netconvert adds no traffic light where OSM has none.

## Settings

| Variable | Purpose |
| --- | --- |
| `SUMO_HOME` | the SUMO installation |
| `ROADRUNNER_BIN` | the folder with `AppRoadRunner.exe` and `CmdRoadRunnerApi.exe`, if RoadRunner is not under `C:\Program Files\RoadRunner` |
| `SUMOTOROADRUNNER_RR_PROJECT` | the RoadRunner project (default `Documents\RoadRunner\SUMOtoRoadRunner`) |
| `SUMOTOROADRUNNER_MAX_AREA_KM2`, `SUMOTOROADRUNNER_MIN_AREA_KM2` | the area size limits (default 10,000 and 0.01) |

## Known limits

- RoadRunner numbers the roads afresh on every import, so the same OSM gives
  the same shapes under other road IDs.
- Where a motorway and its ramp run side by side at a very small angle, some
  lanes still overlap. The `.xodr` and the SUMO network have them alike.
- Some lanes arrive at a junction with no path through it. They end there in
  SUMO as well.
- RoadRunner gets SUMO's traffic lights where they stand, not their timing:
  OpenDRIVE has no signal timing, and SUMO runs its lights actuated. In the
  Simulation video, RoadRunner's lights do not switch; SUMO's lights are shown
  on the left of the page.
- RoadRunner Scenario accepts at most 26,214,400 bytes of map, so a large
  network cannot be simulated in one piece. Such networks are not offered in
  Simulation.
- RoadRunner draws one blended surface where lanes at different heights lie
  close together, and places replayed cars on that surface, so a few cars can
  sit a little above or below their lane, mostly on overlapping ramps.
- Every car in the RoadRunner video is RoadRunner's default sedan.
- RoadRunner holds a lot of memory during a build or a simulation (around
  10 GB for a small city). Close other large programs first.

## Project layout

```text
SUMOtoRoadRunner.bat        launcher: Python, .venv, packages, then the web server
requirements.txt            Python packages
sumotoroadrunner/
  web/                      the local web server and the page (static/)
  flow/                     one Generation turn: the form, the questions, the build call
  generation/               place search, area, road filter, download, netconvert
    roadrunner/             the RoadRunner build
    network_fixes/          fixes for 3D (build without RoadRunner)
  simulation/               schedule, SUMO run, RoadRunner video, side-by-side page
  shared/                   paths, session state, output routing, environment check
tests/                      checks that run without RoadRunner and without internet
```

## Tests

From this folder, with the launcher's `.venv`:

```powershell
.venv\Scripts\python -m tests.test_form_flow
```

See `tests/README.md` for what each test checks. The tests do not start
RoadRunner and do not download anything. Tests that run netconvert are skipped
when SUMO is not installed.

## Data and attribution

Road data © [OpenStreetMap](https://www.openstreetmap.org/copyright)
contributors, available under the Open Database License (ODbL). Networks built
from it are derived from OSM data; credit OpenStreetMap when you share them.

## License

Not chosen yet. Add a `LICENSE` file before publishing.

## Contact

See the [Contact](../README.md#contact) section of the main NSF_OAC README.
