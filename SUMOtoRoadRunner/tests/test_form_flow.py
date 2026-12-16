"""Check the Generation form and the choice buttons, end to end through the web server.

The page has two ways in: the form (POST /api/selection) and the option buttons
for a question on screen (POST /api/choose, an option number). Both are run
here through the real request handler on a free local port, with the two
outside boundaries stubbed: the Nominatim search and the build itself. Nothing
is downloaded, and neither SUMO nor RoadRunner is started.

The last group pins that no language model is involved anywhere: no module of
the package, and no file the page loads, names one.

    python -m tests.test_form_flow
"""
import atexit
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from tests.module_view import module_group
F = module_group("flow")
import sumotoroadrunner.web.server as W
from sumotoroadrunner.shared.memory import clear_all_memory_for_session
from sumotoroadrunner.shared.state import SessionState

CHECKS: list[tuple[str, bool, str]] = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), detail))


# --------------------------------------------------------------------------
# The two boundaries: the place search and the build.
# --------------------------------------------------------------------------
BUILDS = []


def build_stub(area_spec=None, road_label=None, **kwargs):
    BUILDS.append({"label": (area_spec or {}).get("label", "?"),
                   "bbox": (area_spec or {}).get("bbox"),
                   "road": road_label})
    return "output/stub.net.xml"


def _loc(name, west, south, span=0.06):
    east, north = west + span, south + span
    return {
        "display_name": name, "class": "boundary", "type": "administrative",
        "lat": str(south + span / 2), "lon": str(west + span / 2),
        "geojson": {"type": "Polygon", "coordinates": [[
            [west, south], [east, south], [east, north], [west, north], [west, south]]]},
    }


PLACES = {
    "college park": [
        _loc("College Park, Prince George's County, Maryland, United States", -76.95, 38.96),
        _loc("College Park, Fulton County, Georgia, United States", -84.48, 33.63),
    ],
    "greenbelt": [_loc("Greenbelt, Prince George's County, Maryland, United States", -76.90, 38.98)],
    "berwyn heights": [_loc("Berwyn Heights, Prince George's County, Maryland, United States", -76.92, 38.99)],
    "union station": [
        _loc("Union Station, Washington, District of Columbia, United States", -77.010, 38.894, span=0.004),
        _loc("Union Station, Chicago, Illinois, United States", -87.643, 41.877, span=0.004),
    ],
}

F.nominatim_search = lambda query, limit=10, **kw: list(PLACES.get((query or "").strip().lower(), []))
F.build_sumo_from_area = build_stub
atexit.register(clear_all_memory_for_session)

W.SESSION.state = SessionState(open_gui=False)
SERVER = ThreadingHTTPServer(("127.0.0.1", 0), W.Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SERVER.server_port}"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post(route, payload):
    """POST one request; returns (status, the events streamed back, or the JSON error)."""
    request = urllib.request.Request(BASE + route, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with OPENER.open(request, timeout=30) as response:
            body = response.read().decode("utf-8")
            return response.status, [json.loads(line) for line in body.splitlines() if line.strip()]
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def turn(route, payload):
    """One turn: (lines the page would show, the session snapshot after it, builds)."""
    global BUILDS
    BUILDS = []
    status, events = post(route, payload)
    if status != 200:
        return [f"HTTP {status}: {events}"], {}, []
    lines = []
    for event in events:
        if event.get("type") == "block":
            lines.append(event.get("title", ""))
            lines.extend(line.strip() for line in event.get("lines", []))
        elif event.get("type") in ("notice", "error"):
            lines.append((event.get("text") or event.get("message") or "").strip())
    snapshot = next((e for e in reversed(events) if e.get("type") == "state"), {})
    return lines, snapshot, list(BUILDS)


def said(lines, needle):
    return any(needle.lower() in line.lower() for line in lines)


def fresh_session():
    W.SESSION.state = SessionState(open_gui=False)


# --------------------------------------------------------------------------
# 1. A place with two candidates is asked about, and the button picks one.
# --------------------------------------------------------------------------
fresh_session()
lines, snap, builds = turn("/api/selection", {"area_mode": "place", "place": "College Park",
                                              "road_profile": "major_roads"})
check("two places of one name are put to the user, not guessed",
      not builds and snap.get("mode") == "awaiting_location"
      and len(snap.get("location_options", [])) == 2, f"{snap} {lines}")

lines, snap, builds = turn("/api/choose", {"index": 9})
check("an option that is not on screen is refused and the question stays",
      not builds and said(lines, "There is no option 9") and snap.get("mode") == "awaiting_location",
      f"{snap.get('mode')} {lines}")

lines, snap, builds = turn("/api/choose", {"index": 2})
check("the button's number picks that place and builds it",
      len(builds) == 1 and "Georgia" in builds[0]["label"] and snap.get("mode") == "idle",
      f"{builds} {snap.get('mode')}")

# --------------------------------------------------------------------------
# 2. No road class ticked: the road question, answered by number.
# --------------------------------------------------------------------------
fresh_session()
lines, snap, builds = turn("/api/selection", {"area_mode": "place", "place": "Greenbelt"})
keys = [row["key"] for row in snap.get("road_options", [])]
check("with no road ticked the road question is asked",
      not builds and snap.get("mode") == "awaiting_road" and "major_roads" in keys, f"{snap} {lines}")

lines, snap, builds = turn("/api/choose", {"index": 99})
check("a road option out of range is refused and the question is asked again",
      not builds and said(lines, "Invalid road option number") and snap.get("mode") == "awaiting_road",
      f"{snap.get('mode')} {lines}")

lines, snap, builds = turn("/api/choose", {"index": keys.index("major_roads") + 1})
check("the road button builds with that road preset",
      len(builds) == 1 and builds[0]["road"] == F.ROAD_PROFILES["major_roads"]["label"]
      and snap.get("mode") == "idle", f"{builds}")

# --------------------------------------------------------------------------
# 3. A centre with two candidates, and two places combined.
# --------------------------------------------------------------------------
fresh_session()
lines, snap, builds = turn("/api/selection", {"area_mode": "point_radius", "center": "Union Station",
                                              "radius": "1 km", "road_profile": "major_roads"})
check("two centre points of one name are put to the user",
      not builds and snap.get("mode") == "awaiting_location"
      and len(snap.get("location_options", [])) == 2, f"{snap} {lines}")
lines, snap, builds = turn("/api/choose", {"index": 1})
check("the chosen centre builds a radius area around it",
      len(builds) == 1 and builds[0]["bbox"] is not None
      and abs(builds[0]["bbox"][0] - (-77.008)) < 0.05, f"{builds}")

fresh_session()
lines, snap, builds = turn("/api/selection", {"area_mode": "multi_place",
                                              "places": ["Greenbelt", "Berwyn Heights"],
                                              "road_profile": "major_roads"})
check("two places are built as one area", len(builds) == 1, f"{builds} {lines}")

# --------------------------------------------------------------------------
# 4. What the choice route refuses.
# --------------------------------------------------------------------------
fresh_session()
status, body = post("/api/choose", {"index": "two"})
check("an option that is not a number is refused with 400", status == 400, f"{status} {body}")
status, body = post("/api/choose", {})
check("a choice with no option is refused with 400", status == 400, f"{status} {body}")
lines, snap, builds = turn("/api/choose", {"index": 1})
check("a choice with no question waiting builds nothing and says so",
      not builds and said(lines, "No question is waiting"), str(lines))
status, body = post("/api/turn", {"text": "college park major roads"})
check("there is no sentence route", status == 404, f"{status}")

# --------------------------------------------------------------------------
# 5. No language model anywhere.
# --------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
MARKERS = ("ollama", "11434", "llama", "_chat_json", "/api/chat", "/api/generate", "openai", "anthropic")
hits = []
for path in sorted((ROOT / "sumotoroadrunner").rglob("*")):
    if path.suffix not in (".py", ".js", ".html", ".css", ".proto") or "__pycache__" in path.parts:
        continue
    text = path.read_text(encoding="utf-8", errors="replace").lower()
    hits.extend(f"{path.relative_to(ROOT)}: {m}" for m in MARKERS if m in text)
check("no module or page file names a language model or its server", not hits, str(hits[:10]))

requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
check("requirements.txt names no model client", not any(m in requirements for m in MARKERS), requirements)

page = (ROOT / "sumotoroadrunner" / "web" / "static" / "index.html").read_text(encoding="utf-8")
script = (ROOT / "sumotoroadrunner" / "web" / "static" / "app.js").read_text(encoding="utf-8")
check("the page has no sentence box", 'id="text"' not in page and "Conversation" not in page)
check("the page answers questions through /api/choose and never /api/turn",
      "/api/choose" in script and "/api/turn" not in script)

SERVER.shutdown()
SERVER.server_close()

print("=" * 78)
for label, ok, detail in CHECKS:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok and detail:
        print(f"         {detail}")
failed = [label for label, ok, _ in CHECKS if not ok]
print("=" * 78)
print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks pass")
sys.exit(1 if failed else 0)
