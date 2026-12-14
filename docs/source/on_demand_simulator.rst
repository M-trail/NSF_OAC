On-Demand Scenario Simulator
============================

The on-demand scenario simulator is a web page served from a CARLA machine.
A visitor picks a driving scenario, presses **Run simulation**, and gets a
looping video of that scenario simulated in CARLA 0.9.15 with SUMO traffic on
Town04. Visitors need only a browser; CARLA and SUMO run on the server.

.. figure:: https://raw.githubusercontent.com/M-trail/NSF_OAC/main/Picture/OnDemand_Simulator_demo.gif
   :width: 100%
   :alt: On-demand scenario simulator demo

   Recorded from the running page. First, a scenario simulated earlier loads at
   once. Then a new scenario is queued and simulated (time-lapse, one frame
   every 10 s) and plays with its ego safety summary.

The code is in the `OnDemand_Simulator
<https://github.com/M-trail/NSF_OAC/tree/main/OnDemand_Simulator>`_ folder of
the repository.

How a request is served
-----------------------

- **Stored run.** If the same parameter combination was simulated before, the
  stored video plays right away.
- **New run.** Otherwise the request is queued and a new co-simulation is
  rendered on the simulation server. The page shows the queue position, the
  current phase (loading, traffic warm-up, recording, encoding) and an ETA.
  When the run finishes, the video plays and is stored for later visitors.

The page labels every result as "Stored run" or "Simulated on demand", with
the date it was simulated. Each result has a shareable link that encodes its
parameters.

Scenario parameters
-------------------

- **Weather:** clear noon, cloudy noon, light rain, heavy rain, dense fog,
  snow-like, sunset dust, clear night.
- **Traffic density:** light, medium, heavy. Sets the SUMO demand scale and the
  number of CARLA Traffic Manager vehicles.
- **Ego vehicle:** any SUMO-driven car, or a dedicated ego (Tesla Model 3,
  Lincoln MKZ, Nissan Patrol, Mercedes Sprinter, box truck) driven by the CARLA
  Traffic Manager.
- **Tire-road friction:** 0.10 to 1.00 times dry friction, with presets for dry
  (1.0), wet (0.7), snow (0.4) and ice (0.2). Applied to every wheel of all
  CARLA-physics vehicles.
- **Ego target speed:** 60 % to 140 % of the speed limit (dedicated ego only).
- **Camera:** 17 viewpoints on Town04, either following the ego or fixed.

Runs with a dedicated ego vehicle also report a safety summary measured over
the recorded clip: mean and maximum speed, distance driven, hard-braking
events (deceleration above 4 m/s²) and collisions.

Limits of the co-simulation
---------------------------

- Vehicles driven by SUMO are kinematic in CARLA, so tire-road friction acts
  only on the ego vehicle and the CARLA Traffic Manager vehicles.
- Snow is a visual approximation: CARLA 0.9.15 has no snow particles.

Running your own instance
-------------------------

The simulator needs a CARLA 0.9.15 server, SUMO, ``ffmpeg`` and Python 3.8 or
newer. It runs as three processes on the CARLA machine:

.. code-block:: bash

   pip install -r OnDemand_Simulator/requirements.txt
   export SUMO_HOME=/usr/share/sumo CARLA_ROOT=/path/to/carla

   # 1. CARLA on Town04, headless, restarted automatically if it exits
   MAP=/Game/Carla/Maps/Town04 OnDemand_Simulator/tools/carla_server_supervisor.sh 2000 /tmp/carla_logs

   # 2. the render worker
   cd OnDemand_Simulator/vtlas_platform && python worker.py

   # 3. the web server, then open http://localhost:8765
   cd OnDemand_Simulator/vtlas_platform && python server.py --port 8765

See the `README
<https://github.com/M-trail/NSF_OAC/blob/main/OnDemand_Simulator/README.md>`_
for configuration, the HTTP API, and deployment behind a reverse proxy.
