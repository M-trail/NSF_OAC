"""
Package: simulation

Purpose:
- SUMOtoRoadRunner's second mode, Simulation, beside Generation (the network
  builds): a network already built is given invented traffic on a schedule, run
  in SUMO, and the run is filmed in RoadRunner, so the same traffic can be seen
  in 2D and in 3D side by side.

Modules:
- schedule.py: the traffic schedule (randomTrips + duarouter) and the recorded
  SUMO run.
- record.py: that run read back.
- rr_proto.py: RoadRunner's simulation API protos, compiled on first use.
- rr_video.py: RoadRunner plays the record and films it, two videos.
- page.py, view.html: the side-by-side page.
- runs.py: where runs go (simulations/<network>/<time>/), the networks offered.
- pipeline.py: run_simulation(), the whole thing as one turn.
"""
