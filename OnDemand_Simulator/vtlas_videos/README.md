# VTLAS Co-Simulation Video Generator

Batch generator for CARLA + SUMO co-simulation demo videos for the
[M-TRAIL VTLAS](https://mtrail.umd.edu/applications/vtlas) Result Display.

It sweeps over weather, town, traffic volume, and camera viewpoint, and
writes one `.mp4` per (scenario, camera) combination. The on-demand
simulator ([../README.md](../README.md)) calls the same `run_scenario`
function for a single scenario at a time.

## Prerequisites

- CARLA 0.9.15 (packaged release or source build)
- SUMO (tested with 1.23.1) with `SUMO_HOME` set
- A Python environment with `pip install -r ../requirements.txt`
- CARLA's `Co-Simulation/Sumo` folder, found through `CARLA_SUMO_DIR`, this
  folder's parent (if `vtlas_videos/` is copied into `Co-Simulation/Sumo/`),
  or `$CARLA_ROOT/Co-Simulation/Sumo`

## How to run (4 steps)

1. **Activate the Python environment and set the paths**

   ```bash
   source ~/carla-venv/bin/activate
   export SUMO_HOME=/usr/share/sumo
   export CARLA_SUMO_DIR=/path/to/carla/Co-Simulation/Sumo
   ```

2. **Make sure a CARLA server is running on `localhost:2000`**

   The script does *not* start CARLA. Either:

   - run it headless with automatic restart:

     ```bash
     MAP=/Game/Carla/Maps/Town04 ../tools/carla_server_supervisor.sh 2000 /tmp/carla_logs
     ```

   - or, for a source build, open the editor (`make launch-only` in the
     CARLA folder) and click **▶ Play**.

   Verify it's up:

   ```bash
   python $CARLA_ROOT/PythonAPI/util/config.py --list
   ```

3. **Edit `scenarios.yaml`**. Two modes:

   - **`matrix:`** (recommended) — Cartesian product of `weathers` ×
     `tiers` × `camera_packs`. Each row sets `duration_s`, `warmup_s`,
     `output_layout`, etc. from `defaults:`.
   - **`scenarios:`** (legacy list) — each entry merges with `defaults:`.

   Example legacy row:

   ```yaml
   - town: Town04
     weather: snow_like
     tag: highway_winter
   ```

   **Output folders** — set `defaults.output_layout` to:

   - `by_weather_traffic` → `<out>/<weather>/<light|med|heavy>/…mp4`
   - `by_weather` → `<out>/<weather>/…mp4`
   - `by_traffic_weather` → `<out>/<tier>/<weather>/…mp4`
   - `flat` → all files directly under `<out>/`

   Available knobs (list mode):
   - `town`: `Town01` / `Town04` / `Town05`
     (only these have prebuilt SUMO net + routes)
   - `weather`: any key in [`weather_presets.py`](weather_presets.py)
     (`clear_noon`, `cloudy_noon`, `light_rain`, `heavy_rain`,
     `dense_fog`, `snow_like`, `sunset_dust`, `night_clear`)
   - `traffic_scale`: float, passed straight to SUMO `--scale`
     (`0.4` light, `1.0` medium, `2.5` heavy)
   - `cameras`: list of camera ids defined for that town in
     [`camera_poses.py`](camera_poses.py) (`dashcam`, `bev`)
   - `width`, `height`, `fps`, `step_length`, `warmup_s`, `duration_s`,
     `tag`, plus `extra_vehicles` for CARLA autopilot fillers
   - `warmup_s`: co-simulation ticks **before recording** so NPC/SUMO
     traffic fills the scene; default in `scenarios.yaml` is **45s**
     (`step_length`=0.05 ⇒ 900 ticks). For near-full SUMO departures over
     a long `rou.xml`, try **90–120** in YAML or `--warmup-s 90`.

4. **Generate**

   ```bash
   cd OnDemand_Simulator/vtlas_videos
   python generate_videos.py --scenarios scenarios.yaml --out output
   # Optionally override warmup for every scenario without editing YAML:
   python generate_videos.py --scenarios scenarios.yaml --out output --warmup-s 90
   ```

   Output filenames look like:
   `Town04__snow_like__scale1__dashcam__highway_winter.mp4`

## Run only a subset

```bash
python generate_videos.py --only highway_winter city_storm
```

## Add a new town

The 3 prebuilt sumocfg/net/rou sets only cover Town01/04/05. To add e.g.
Town03:

```bash
cd $CARLA_ROOT/Co-Simulation/Sumo
python util/netconvert_carla.py \
    $CARLA_ROOT/Unreal/CarlaUE4/Content/Carla/Maps/OpenDrive/Town03.xodr \
    --output examples/net/Town03.net.xml --guess-tls

# then generate routes (e.g. with SUMO's randomTrips.py) and create
# examples/Town03.sumocfg pointing at them, and add an entry under
# CAMERA_POSES["Town03"] in camera_poses.py.
```

## Troubleshooting

- **`time-out ... 127.0.0.1:2000`** – CARLA server isn't running, or
  Editor is open but Play isn't pressed. See step 2.
- **`Spawn failed because of collision at spawn position`** – the Town
  loaded into CARLA doesn't match the SUMO net being used. The script
  forces a `client.load_world(town)` per scenario so this normally only
  happens if the Town's content failed to fully load; increase
  `--settle-seconds` instead; `warmup_s` controls traffic fill time.
- **All-black BEV mp4** – the static camera coords in
  `camera_poses.py` are above geometry that's not fully loaded yet, or
  the spot is bad. Use the editor `Spectator` view to pick coords, then
  edit `camera_poses.py`.
- **Follow-cam scenario was skipped** – warmup ended before SUMO had any
  vehicle mirrored into CARLA. Increase `traffic_scale`, or `warmup_s`,
  or both.
