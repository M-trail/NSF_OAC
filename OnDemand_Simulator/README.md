# On-Demand Scenario Simulator (CARLA + SUMO)

A web page where a visitor picks a driving scenario (weather, traffic density,
ego vehicle, tire-road friction, target speed and camera), presses
**Run simulation**, and gets a looping video of that scenario simulated in
CARLA 0.9.15 co-simulated with SUMO on Town04.

<p align="center">
  <img src="../Picture/OnDemand_Simulator_demo.gif" width="860" alt="On-demand scenario simulator demo">
</p>
<p align="center"><sub>Recorded from the running page. First, a scenario simulated earlier loads at once. Then a new scenario is queued and simulated (time-lapse, one frame every 10 s) and plays with its ego safety summary.</sub></p>

- If that exact parameter combination was simulated before, its stored run
  plays immediately.
- Otherwise the request is queued and a new CARLA + SUMO run is rendered on
  the simulation server. The page shows the queue position, the current phase
  (loading → traffic warm-up → recording → encoding) and an ETA. The video
  plays when the run finishes and is cached for the next visitor.

The page says which case applies ("Stored run, simulated on …" or
"Simulated on demand on …"). Every run has a shareable link: the parameters
go in the URL hash (`#weather=heavy_rain&traffic=med&…`), and opening the
link runs that scenario. Runs with a chosen ego vehicle also report a safety
summary measured during the clip: mean and max speed, distance driven,
hard-braking events and collisions.

```
 browser ──HTTP──> server.py ──SQLite (data/vtlas.db)──> worker.py ──subprocess──> render_job.py
   (web/)          API + video files    jobs / videos / heartbeat    one job at a time    generate_videos.run_scenario
                                                                                            └─> CARLA + SUMO
```

## Parameters and what they change in the simulation

| Field | Values | Effect |
|---|---|---|
| Weather | 8 presets from `vtlas_videos/weather_presets.py` | `carla.WeatherParameters` |
| Traffic density | light / med / heavy | SUMO `--scale` plus a number of CARLA Traffic Manager vehicles (same tiers as `vtlas_videos/scenarios.yaml`) |
| Ego vehicle | `traffic`, or a blueprint (Tesla Model 3, Lincoln MKZ, Nissan Patrol, Sprinter van, box truck) | `traffic`: vehicle-mounted cameras ride a random SUMO-driven vehicle. A blueprint spawns a dedicated CARLA-physics ego on Traffic Manager autopilot. |
| Tire-road friction | 0.10–1.00 × dry (presets: dry 1.0, wet 0.7, snow 0.4, ice 0.2) | multiplies every wheel's `tire_friction` on all CARLA-physics vehicles: the ego and the Traffic Manager vehicles |
| Ego target speed | 60–140 % of the speed limit | `TrafficManager.vehicle_percentage_speed_difference` (dedicated ego only) |
| Camera | 17 Town04 viewpoints from `vtlas_videos/camera_poses.py` | vehicle-mounted cameras follow the ego; fixed cameras are placed in the world |

Two limits come from the co-simulation itself, and the page states both:

- **SUMO-driven vehicles are kinematic in CARLA.** The CARLA-SUMO bridge spawns
  them with `SetSimulatePhysics(False)`, so friction cannot act on them.
- **Snow is a visual approximation.** CARLA 0.9.15 has no snow particles.

The cache key is a hash of the normalized parameters (`params.cache_key`).
On-demand clips use `VTLAS_WARMUP_S` + `VTLAS_DURATION_S` (default 60 s of
traffic warm-up, then 60 s recorded at 1280×720, 20 fps). A run takes about
6 minutes on an RTX A6000 with medium traffic.

## Requirements

- CARLA 0.9.15 server (packaged release or source build) and its
  `Co-Simulation/Sumo` folder
- SUMO with `SUMO_HOME` set (tested with 1.23.1)
- Python 3.8+ with the packages in [`requirements.txt`](requirements.txt)
- `ffmpeg` and `ffprobe` (NVENC is used when available, otherwise libx264)

```bash
python3 -m venv ~/carla-venv && source ~/carla-venv/bin/activate
pip install -r OnDemand_Simulator/requirements.txt
export SUMO_HOME=/usr/share/sumo
export CARLA_ROOT=/path/to/carla            # used to find Co-Simulation/Sumo
```

The generator looks for CARLA's `Co-Simulation/Sumo` folder in
`CARLA_SUMO_DIR`, then in its own parent folder (if you copy `vtlas_videos/`
into `Co-Simulation/Sumo/`), then in `$CARLA_ROOT/Co-Simulation/Sumo`.

## Running it

All three processes run on the CARLA machine, with the environment above.

1. **CARLA server on Town04**, headless, with automatic restart:

   ```bash
   MAP=/Game/Carla/Maps/Town04 OnDemand_Simulator/tools/carla_server_supervisor.sh 2000 /tmp/carla_logs
   ```

2. **Worker** (renders queued jobs one at a time):

   ```bash
   cd OnDemand_Simulator/vtlas_platform
   python worker.py
   ```

   Rendering uses the worker's own interpreter. If the worker runs under a
   Python without `carla`, point `VTLAS_CARLA_PYTHON` at one that has it.

3. **Web server** (standard library only):

   ```bash
   cd OnDemand_Simulator/vtlas_platform
   python server.py --port 8765            # listens on 127.0.0.1 by default
   ```

   Open `http://localhost:8765`. From another computer, use an SSH tunnel:
   `ssh -N -L 8765:localhost:8765 user@simulation-server`.

4. **Optional: seed the cache** with clips made by the batch generator
   (`vtlas_videos/generate_videos.py --scenarios scenarios.yaml`). This
   converts them to H.264 and skips broken clips shorter than 5 s:

   ```bash
   python import_library.py --src ../vtlas_videos/output
   ```

The worker survives CARLA restarts. While the CARLA port is down, jobs stay
queued and the page shows "Simulator offline". When the port comes back, the
worker waits `VTLAS_CARLA_SETTLE_S` (120 s) before the next job, because
spawning sensors on a map that is still loading can crash UE4. A failed job is
retried once (`VTLAS_MAX_ATTEMPTS`), and each attempt's log is in
`data/logs/job<id>.log`.

**Do not health-check CARLA by connecting to its RPC port.** A client that
connects and drops right away can crash the CARLA 0.9.15 RPC server
(`close: Bad file descriptor`, SIGSEGV). The worker reads the kernel's LISTEN
table (`/proc/net/tcp`) instead.

### Configuration

Every value in [`vtlas_platform/config.py`](vtlas_platform/config.py) can be
overridden with an environment variable named `VTLAS_<NAME>`. The common ones:

| Variable | Default | Meaning |
|---|---|---|
| `VTLAS_CARLA_HOST` / `VTLAS_CARLA_PORT` | `localhost` / `2000` | CARLA server the worker drives |
| `VTLAS_TM_PORT` | `8010` | Traffic Manager port (any free port) |
| `VTLAS_CARLA_PYTHON` | the worker's interpreter | Python with `carla` installed |
| `VTLAS_DATA` | `vtlas_platform/data` | SQLite database, videos, logs |
| `VTLAS_WARMUP_S` / `VTLAS_DURATION_S` | `60` / `60` | on-demand warm-up and clip length |
| `VTLAS_HOST` / `VTLAS_PORT` | `127.0.0.1` / `8765` | web server address |
| `VTLAS_MAX_ACTIVE_PER_CLIENT` / `VTLAS_MAX_QUEUE` | `2` / `30` | abuse limits |

### Use a dedicated CARLA instance

The worker reloads maps, changes the weather and spawns and destroys actors on
the server it drives, so do not share that server with other experiments.
To run a second instance next to one on port 2000:

```bash
MAP=/Game/Carla/Maps/Town04 OnDemand_Simulator/tools/carla_server_supervisor.sh 2100 /tmp/carla_logs_vtlas
VTLAS_CARLA_PORT=2100 VTLAS_TM_PORT=8110 python worker.py
```

## Running it as a service

[`tools/vtlas_service.sh`](tools/vtlas_service.sh) starts CARLA, the worker
and the web server as background processes that keep running after you log
out. It writes logs and PID files to `vtlas_platform/data/run/`:

```bash
cp OnDemand_Simulator/tools/vtlas_service.env.example OnDemand_Simulator/tools/vtlas_service.env   # then edit
OnDemand_Simulator/tools/vtlas_service.sh start            # add --tunnel for a public address
OnDemand_Simulator/tools/vtlas_service.sh status
OnDemand_Simulator/tools/vtlas_service.sh stop
```

## Putting it on a public website

**Quick public link (Cloudflare quick tunnel).** For a machine without a
public IP, `vtlas_service.sh start --tunnel` also runs
[`cloudflared`](https://github.com/cloudflare/cloudflared/releases) and prints
a public `https://<random>.trycloudflare.com` address. No Cloudflare account is
needed. The address changes every time the tunnel restarts, and Cloudflare
offers quick tunnels for testing without an uptime guarantee. Use it for demos,
and use a named tunnel or a reverse proxy for a permanent address. The server
runs with `--trust-proxy`, so per-visitor limits use Cloudflare's
`CF-Connecting-IP` header.

**Reverse proxy.** `server.py` works behind a reverse proxy. With nginx, serve
the videos directly and pass everything else through:

```nginx
location /vtlas-sim/videos/ { alias /path/to/OnDemand_Simulator/vtlas_platform/data/videos/; }
location /vtlas-sim/        { proxy_pass http://127.0.0.1:8765/;
                              proxy_set_header X-Forwarded-For $remote_addr; }
```

Start the server with `--trust-proxy` so per-visitor limits use the real
client address (the last `X-Forwarded-For` entry), and embed the page with `<iframe src="/vtlas-sim/">`. All URLs
in the page and the API are relative, so any sub-path works.

## API

| Method and path | Returns |
|---|---|
| `GET api/options` | form schema (parameter choices, ranges, defaults) and status |
| `GET api/status` | simulator and worker status, queue length, stored-run counts |
| `POST api/simulate` (JSON parameters) | `200 {"state": "ready", "video": …}` for a stored run, `202` with the queued job (`job_id`, `state`, `phase`, `progress`, …), `400` for invalid parameters, `429` at a limit |
| `GET api/jobs/<id>` | job state, phase, progress, queue position, ETA, and the video when done |
| `GET videos/<key>.mp4` | the H.264 video (supports HTTP range requests) |

## Files

| Path | Role |
|---|---|
| `vtlas_platform/params.py` | form schema, validation and normalization, cache key, mapping to a generator `Scenario` |
| `vtlas_platform/store.py` | SQLite tables `videos`, `jobs`, `meta` |
| `vtlas_platform/server.py` | HTTP API, static page, video serving with range support |
| `vtlas_platform/worker.py` | job loop, heartbeat, retries, transcoding, cache registration |
| `vtlas_platform/render_job.py` | one CARLA + SUMO run; streams progress to the worker as `@@VTLAS {json}` lines |
| `vtlas_platform/transcode.py` | ffprobe checks and H.264 encoding |
| `vtlas_platform/import_library.py` | registers batch-generated clips as stored runs |
| `vtlas_platform/web/` | the page (HTML, CSS, JavaScript; no build step) |
| `vtlas_videos/generate_videos.py` | the CARLA + SUMO scenario runner, also usable as a batch video generator ([README](vtlas_videos/README.md)) |
| `vtlas_videos/weather_presets.py`, `camera_poses.py` | weather presets and Town04 camera viewpoints |
| `vtlas_videos/vehicle_size_filter.py` | keeps buses and large trucks out of the background traffic pool |
| `tools/carla_server_supervisor.sh` | keeps a headless CARLA server running |
| `tools/vtlas_service.sh` | starts/stops CARLA, worker, web server and an optional Cloudflare quick tunnel in the background |

## Patch for CARLA's co-simulation folder

[`patches/carla-0.9.15-cosim.patch`](patches/carla-0.9.15-cosim.patch) makes
three small changes to CARLA 0.9.15's `Co-Simulation/Sumo` folder:

- `SimulationSynchronization` takes a `tm_port` argument (and
  `run_synchronization.py` a `--tm-port` flag), so the Traffic Manager can use
  a port other than 8000.
- `sumo_simulation.py` reads the SUMO network with `sumolib` directly, which
  recent SUMO releases need.
- `SimulationSynchronization.close()` always closes the SUMO connection, even
  if CARLA-side cleanup fails, so the next run can start SUMO again.

```bash
cd $CARLA_ROOT/Co-Simulation/Sumo
git apply /path/to/NSF_OAC/OnDemand_Simulator/patches/carla-0.9.15-cosim.patch   # or: patch -p1 < …
```

Without the patch, `generate_videos.py` still runs. It sees that
`SimulationSynchronization` has no `tm_port` argument, logs a warning and uses
Traffic Manager port 8000.
