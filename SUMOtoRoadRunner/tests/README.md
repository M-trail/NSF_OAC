# Tests

Each test is a script that prints one line per check and ends with
`N/N checks pass`. It exits with 1 if any check fails. Run them from the project
folder with the launcher's `.venv`:

```powershell
.venv\Scripts\python -m tests.test_area_guard
```

None of them starts RoadRunner or downloads anything: the place search, the
OSM download and RoadRunner are replaced by stubs where a test reaches them.
Checks that run the real netconvert are skipped when SUMO is not installed.
The Simulation test also checks the RoadRunner behaviour asset when the
RoadRunner project has the stock one, and skips that check otherwise.

| Test | What it checks |
| --- | --- |
| `test_form_flow` | the Generation form and the option buttons, through the real web server on a free local port: a place asked about and picked, the road question, a centre with two candidates, two places joined, refused choices, and that no file of the package names a language model |
| `test_area_guard` | the area size limits, the messages for a wrong bounding box, radius or missing place, that every area kind and the road answer are guarded, how a question is shown once, and the road classes with their ramps |
| `test_netconvert_options` | the `roadrunner` characteristic and the netconvert command, pinned flag by flag, and the output file names |
| `test_network_fixes` | the fixes for 3D used when building without RoadRunner, on hand-made networks and a small converted OSM file |
| `test_opendrive` | how the `.xodr` is written and finished when building without RoadRunner |
| `test_xodr_paths` | that the `.xodr`'s junction paths are drawn as the SUMO network draws them |
| `test_roadrunner` | the RoadRunner build's own steps that run without RoadRunner: the OSM cut, lanes moved apart, merges, grades, junction folding, the SUMO network made from an `.xodr`, signals, and the order of steps with RoadRunner stubbed |
| `test_simulation` | the traffic schedule, the SUMO record, the side-by-side page, byte ranges for video, and the parts of the RoadRunner video step that run without RoadRunner |

`module_view.py` lets a test replace a name (for example the place search) in
every module that imported it, so a stub reaches the whole flow.
