SUMO-RoadRunner Network Conversion (SUMOtoRoadRunner)
=====================================================

SUMOtoRoadRunner is a local web application that generates a SUMO network and
a matching OpenDRIVE file from OpenStreetMap (OSM) data. OpenDRIVE is the road
format of 3D tools such as RoadRunner and CARLA, so with the matching file a
SUMO simulation can be replayed in 3D as it ran.

.. figure:: https://raw.githubusercontent.com/M-trail/NSF_OAC/main/Picture/SUMOtoRoadRunner_overview.png
   :width: 100%
   :alt: Map data to RoadRunner, the 3D road file and the SUMO network (top), and a SUMO run replayed in RoadRunner (bottom)

The code is in the `SUMOtoRoadRunner
<https://github.com/M-trail/NSF_OAC/tree/main/SUMOtoRoadRunner>`_ folder of
the repository.

Network Generation and Replay
-----------------------------

In the Generation mode, users specify an area and road classes through a form.
The application then downloads the OSM data, and RoadRunner (R2026b) imports
it, constructs the 3D roads and exports an OpenDRIVE 1.4 file. After the
correction rules below, netconvert (SUMO 1.27.1) converts this file into the
SUMO network.

In the Simulation mode, the application runs SUMO on a generated network and
films the same vehicles in RoadRunner. Both views are then presented side by
side with a single slider.

SUMOtoRoadRunner runs on Windows and requires `SUMO
<https://sumo.dlr.de/docs/>`_ and `RoadRunner
<https://www.mathworks.com/products/roadrunner.html>`_ (license required).

.. figure:: https://raw.githubusercontent.com/M-trail/NSF_OAC/main/Picture/SUMOtoRoadRunner_screens.png
   :width: 100%
   :alt: The Generation and Simulation modes of SUMOtoRoadRunner

   The Generation mode of SUMOtoRoadRunner after a build for Riverdale Park
   (MD) (left). The Simulation mode of SUMOtoRoadRunner after a run on the
   same network (right).

.. figure:: https://raw.githubusercontent.com/M-trail/NSF_OAC/main/Picture/SUMOtoRoadRunner_replay.gif
   :width: 100%
   :alt: A SUMO run and the same vehicles filmed in RoadRunner

   A SUMO run (left) and the same vehicles filmed in RoadRunner (right) at a
   junction in Riverdale Park (MD).

Correction Rules
----------------

Five general rules correct recurring problems in RoadRunner's OpenDRIVE export
consistently in every area, without manual editing:

- **Lane Separation:** Where two roads overlap outside a junction, the
  yielding road is shifted aside by the overlap plus 0.2 m.
- **Merge Connection:** A ramp path that narrows from at least 3 m to under
  0.3 m keeps its width and continues into the nearest full lane. Ramp lanes
  without a path also receive one.
- **Grade Smoothing:** Height spikes steeper than 30% are smoothed into a
  single cubic curve, while junction elevations remain fixed.
- **Tiny-Road Folding:** Two junctions connected by a road shorter than 1 m
  are merged into one in the copy supplied to netconvert.
- **Traffic-Light Placement:** Because RoadRunner's OSM import places no
  signals, a signal is added at each approach controlled by a SUMO traffic
  light, with one controller per SUMO program.

Evaluation in Six U.S. Cities
-----------------------------

The conversion was evaluated in Springfield (VA), College Park (MD), Beverly
Hills (CA), Riverdale Park (MD), Aspen (CO) and Hoboken (NJ). The center line
of every drivable OpenDRIVE lane was sampled every 1 m and matched with the
nearest SUMO lane traveling in the same direction. The agreement was measured
as the share of points in the same position:

.. math::

   S = \frac{\text{number of points with } d \le 5\,\text{cm} \text{ and } |\Delta z| \le 5\,\text{cm}}{\text{number of points}} \times 100\,\%

Here, *d* denotes the horizontal distance to that lane's center line, and
*Δz* represents the height difference. In each city, a SUMO run of 1,200
trips was replayed in RoadRunner from 600 to 660 s. Every vehicle was compared
with SUMO every 0.1 s. The results are as follows:

- Lanes at least 2 m wide are in the same position on 99.909% or more of their
  length, and junction paths on 98.59 to 99.68%.
- Every replayed vehicle remains within 0.7 cm of its SUMO position and
  appears and disappears at the same times.
- Heights agree within 5 cm for 99.27 to 99.996% of the replay samples.

It is important to note that the position agreement hardly depends on the
rules, because the SUMO network takes its lanes and junction paths from
RoadRunner's own OpenDRIVE file. This does not make the rules any less
important. They shape how the vehicles move, which the position agreement
alone does not reveal. Without them, vehicles on neighboring roads might drive
through each other where the roads overlap. Vehicles on some ramp lanes might
not continue into the road the ramp joins. SUMO's vehicles might also climb
height spikes that the 3D road does not have and so run above it. They might
cross some junctions on paths that the 3D scene does not have, and they would
stop at junctions where the 3D scene shows no traffic light.

Running SUMOtoRoadRunner
------------------------

On Windows 10 or 11, double-click ``SUMOtoRoadRunner.bat`` in the
``SUMOtoRoadRunner`` folder. On first start, it creates a Python environment,
installs the packages and opens the page at ``http://127.0.0.1:8767``.

See the `README
<https://github.com/M-trail/NSF_OAC/blob/main/SUMOtoRoadRunner/README.md>`_
for requirements, settings, the files a build produces and the known limits.
