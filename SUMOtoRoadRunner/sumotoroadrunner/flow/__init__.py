"""
File: flow/__init__.py

Purpose:
- The steps from a filled-in Generation form to a built network: finding the
  area, asking which candidate or which roads when that is not settled, and
  starting the build.

Modules, from the front door inwards:
- turns.py:        the two kinds of turn the browser sends. run_selection_turn() takes the
                   form, run_choice_turn() the number of the option picked for a question.
- new_request.py:  from the request to an area: bbox, point and radius, one place, or several.
- center_point.py: the centre of a point-and-radius area, including the junction of two streets.
- places.py:       place candidates, the state / country filter, several places as one area,
                   and choosing one from a list.
- build.py:        from a chosen area to a network: the road question, then the build.
- messages.py:     what the user is told when the area on the form is missing or malformed.
- common.py:       small helpers the steps above share.
- output.py:       what a turn prints: print_ui(), print_question(), print_debug().
A module only imports the ones listed below it.

Flow:
- run_selection_turn() builds a request from the form fields and hands it to
  flow_start_new_request().
- A bbox or a centre given as coordinates is used as it is. A place name or a
  named centre is searched on OpenStreetMap (Nominatim); the state / country
  field narrows the candidates.
- A centre is searched as written, then narrowed by its qualifier, and a
  junction of two streets is found where the streets meet (center_point.py).
- Several places become one area. A candidate further than 5 km from every
  candidate of another place in the list is not offered.
- If more than one candidate is left, the session waits in awaiting_location
  and the page shows the candidates as buttons. run_choice_turn() takes the
  number of the one picked.
- If no road class was ticked, the session waits in awaiting_road and the page
  shows the road presets as buttons, answered the same way.
- Once the area and the roads are settled, build.py calls generation/build.py.

Notes:
- Downloading and SUMO execution stay inside generation/.
- Session memory is kept under temp/memory/session_<pid>, one directory per
  running process, only while the program runs.
"""
