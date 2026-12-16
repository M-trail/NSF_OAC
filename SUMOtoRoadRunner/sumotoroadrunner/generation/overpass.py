"""
File: generation/overpass.py

Purpose:
- Downloads the source OSM for a build, straight from Overpass, as raw OSM XML.

Why not OSMnx, which this replaces
----------------------------------
OSMnx is an Overpass client, so this is not a change of data source. It is the
removal of a round trip: OSMnx converts the response into a routing graph and
then writes that graph back out as OSM XML, and a graph cannot hold everything
an OSM file holds. Measured on College Park, same bbox, same netconvert command:

    way tag keys                    11  ->  93
    node tag keys                    3  ->  57
    ways carrying turn:lanes         0  ->  153
    type=restriction relations       0  ->  89   (they remove 61 connections)
    roundabout edges with a reverse  34 of 87  ->  0 of 66

The roundabout line is the one that started this. A `junction=roundabout` way
with no `oneway` tag is one-way by OSM convention; the graph has no place to
put that, so the export fills the gap with `oneway="no"` - a statement the
source never made. On Sejong that happened to 176 of 257 roundabouts and all
176 came out of netconvert bidirectional.

The turn:lanes line is the other half: the build's default command already
passes `--osm.turn-lanes true`, and until now there was nothing in the file for
it to read.

Four ways a request fails, and only two are worth retrying
-----------------------------------------------------------
Measured against the live servers. Two of the four arrive as HTTP 200:

    429  slot busy         retry, after the time /api/status names
    504  server busy       retry, long backoff, then the fallback host
    200  <remark> runtime error ...   do NOT retry - deterministic
    200  no elements, no remark      the area genuinely has no such roads

A remark body is a well-formed <osm> document with nothing in it, so passing it
on would reach netconvert as "Error: No nodes loaded." - which reads as a broken
area rather than as a server that ran out of memory on this one. It is rejected
here, and the server's own "it would need at least NN MB" is quoted back.

Large areas
-----------
Not by guessing a chunk size from the area: road density varies by more than a
hundredfold between a new town and a city centre, so any area threshold is
wrong somewhere. The server says what it needs, so the split is on demand -
ask, and if the answer is "ran out of memory" or "timed out", quarter the box
and ask again. Measured, most areas never split: College Park 29.8 km2 came
back in 2.0 s, Sejong 919.6 km2 in 14.5 s, Washington 414.7 km2 in 18.9 s, all
in one query, against a 512 MiB server budget that holds about ten Washingtons.

Main Functions:
- road_query(): the Overpass QL for one bbox and one road filter.
- fetch_osm(): the whole download, with retries, splitting and the cache.
- fetch_bodies(): the same download for any query builder, without the cache.
- write_merged(): one OSM file from one or more responses.
- OverpassError / OverpassEmpty: what the caller distinguishes.

Notes:
- The road filter is already Overpass QL. road_filter._make_custom_filter() emits
  `["highway"~"^(motorway|...)$"]`, which is exactly what OSMnx was handed and
  exactly what the query needs, so no road wording is reinterpreted here.
- One request at a time, never two. The usage policy asks for at most two, and
  a build is one area.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import requests

# Named so the server's operators can see who is asking. Sending OSMnx's
# user agent after removing OSMnx would be a false claim, and the usage policy
# asks for a real one.
USER_AGENT = "SUMOtoRoadRunner/1.0 (SUMO network builder; local use)"

# Live data, two concurrent slots per client, 512 MiB per query.
PRIMARY = "https://overpass-api.de/api"
# Only after the primary's budget is spent, and it is not an equivalent: it was
# measured 41 days behind the primary on the same minute, so what it returns is
# reported as stale rather than used silently.
FALLBACK = "https://overpass.kumi.systems/api"
STALE_AFTER_HOURS = 48.0

# The server's own query budget. The socket has to outlast it, plus the slot
# wait and the time to stream tens of megabytes back.
QUERY_TIMEOUT_S = 180
CLIENT_TIMEOUT_S = 240
# The whole fetch of one box on one host, retries included.
HOST_BUDGET_S = 300.0

# How many times a box may be quartered. Four levels is 256 boxes, far past
# anything the area guard allows through.
MAX_SPLIT_DEPTH = 4
# A box this small that still will not fetch is not going to be helped by
# splitting it again.
MIN_SPLIT_SPAN_DEG = 0.002

# A response that says it ran out of memory or ran out of time. Both arrive as
# HTTP 200 with a well-formed but empty document.
_REMARK_ERROR = re.compile(r"runtime error", re.I)


class OverpassError(RuntimeError):
    """The download did not happen, and the reason is worth showing."""


class OverpassEmpty(RuntimeError):
    """The download happened and the area holds none of the roads asked for."""


@dataclass
class FetchReport:
    """What the download cost and what it is, for the build summary."""
    bytes_downloaded: int = 0
    queries: int = 0
    boxes: int = 1
    seconds: float = 0.0
    host: str = ""
    osm_base: str = ""
    from_cache: bool = False
    stale_hours: float = 0.0
    notes: list[str] = field(default_factory=list)

    def report_lines(self) -> list[str]:
        lines = [
            f"  {'Source':<21}: {self.host or 'cache'}"
            + ("  (from this machine's cache)" if self.from_cache else ""),
            f"  {'Downloaded':<21}: {self.bytes_downloaded / 1024.0 ** 2:.1f} MB"
            f" in {self.queries} quer{'y' if self.queries == 1 else 'ies'}"
            + (f" over {self.boxes} boxes" if self.boxes > 1 else "")
            + f", {self.seconds:.1f}s",
        ]
        if self.osm_base:
            lines.append(f"  {'OSM data as of':<21}: {self.osm_base}"
                         + (f"  ({self.stale_hours:.0f} hours old)"
                            if self.stale_hours > STALE_AFTER_HOURS else ""))
        lines.extend(f"  NOTE: {note}" for note in self.notes)
        return lines


# =========================
# THE QUERY
# =========================

def road_query(bbox: tuple[float, float, float, float], road_filter: str) -> str:
    """The Overpass QL for one bbox and one road filter.

    bbox is (west, south, east, north), which is what the rest of the package
    passes around; Overpass wants (south, west, north, east).

    Every part of this was chosen against a measurement:

    - `out body` rather than `out meta`. Meta is version, timestamp, changeset,
      uid and user on every element - 43% of the bytes on College Park - and
      the network netconvert builds from the two is byte-identical, even with
      --osm.all-attributes and --osm.extra-attributes all.
    - `node(w.roads)` rather than the `>` recursion. On a set of ways they are
      the same thing, but `>` also follows relation members, so it would drag
      in the from-way and to-way of every restriction - including road classes
      the request excluded. `node(w)` cannot.
    - `rel(bw.roads)["type"="restriction"]` and no other relation type.
      netconvert reads no other kind: its only relation options are for public
      transport, which this tool does not use. Asking for every relation
      instead cost 35% more bytes and produced an identical network.
    - no `[maxsize:]`. The server default is 512 MiB, and declaring more makes
      the request compete for a larger reservation and be refused with 504.
    """
    west, south, east, north = bbox
    box = f"{south:.7f},{west:.7f},{north:.7f},{east:.7f}"
    return (
        f"[out:xml][timeout:{QUERY_TIMEOUT_S}];\n"
        f"way{road_filter}({box})->.roads;\n"
        f"(.roads; node(w.roads); rel(bw.roads)[\"type\"=\"restriction\"];);\n"
        f"out body;\n"
    )


# =========================
# ONE REQUEST
# =========================

def _slot_wait_seconds(host: str, session: requests.Session) -> float:
    """How long the server says to wait, from its own status page.

    A 429 carries no Retry-After; /api/status is the only machine-readable
    answer. Both clocks in it are the server's, so the difference is taken
    there rather than against ours.
    """
    try:
        answer = session.get(f"{host}/status", timeout=30,
                             headers={"User-Agent": USER_AGENT})
        text = answer.text
    except requests.RequestException:
        return 30.0
    if re.search(r"^\s*\d+\s+slots? available now", text, re.M):
        return 0.0
    now = re.search(r"^Current time:\s*(\S+)", text, re.M)
    after = re.search(r"Slot available after:.*?in (\d+) seconds", text, re.S)
    if after:
        return max(5.0, min(90.0, float(after.group(1)) + 1.0))
    if now:
        return 5.0
    return 30.0


def _remark_of(body: bytes) -> str:
    """The server's own complaint, if the 200 it sent is really a failure."""
    # Read from the tail: a remark is the last child, and the body may be many
    # megabytes of perfectly good data followed by one.
    tail = body[-4000:] if len(body) > 4000 else body
    found = re.search(rb"<remark>\s*(.*?)\s*</remark>", tail, re.S)
    if not found:
        return ""
    said = found.group(1).decode("utf-8", "replace").strip()
    return said if _REMARK_ERROR.search(said) else ""


def _one_request(host: str, query: str, session: requests.Session,
                 report: FetchReport) -> bytes:
    """One box from one host, with the retries that are worth making.

    Returns the response body. Raises OverpassError with the reason when the
    host will not answer, and a MemoryError-shaped OverpassError - carrying the
    server's own words - when the box is too big for it, so the caller knows to
    split rather than to give up.
    """
    deadline = time.monotonic() + HOST_BUDGET_S
    attempts = 0
    last = ""

    while time.monotonic() < deadline and attempts < 4:
        attempts += 1
        report.queries += 1
        try:
            answer = session.post(
                f"{host}/interpreter", data={"data": query},
                timeout=CLIENT_TIMEOUT_S,
                headers={"User-Agent": USER_AGENT})
        except requests.Timeout:
            last = f"the request timed out after {CLIENT_TIMEOUT_S}s"
            time.sleep(15.0 * attempts)
            continue
        except requests.RequestException as exc:
            last = f"{type(exc).__name__}: {exc}"
            time.sleep(15.0 * attempts)
            continue

        if answer.status_code == 429:
            # Slots busy. The refusal itself costs about twelve seconds, so
            # this waits for the time the server names rather than spinning.
            last = "the server refused: too many requests from this address"
            wait = _slot_wait_seconds(host, session)
            if time.monotonic() + wait > deadline:
                break
            time.sleep(wait)
            continue

        if answer.status_code == 504:
            # The whole server is busy, not this client. Slot polling says
            # nothing about it, so this is a plain backoff.
            last = "the server was too busy to answer"
            wait = 60.0 * attempts
            if time.monotonic() + wait > deadline:
                break
            time.sleep(wait)
            continue

        if answer.status_code != 200:
            last = f"the server answered {answer.status_code}"
            break

        body = answer.content
        if b"<osm" not in body[:2000]:
            # A 200 that is not an OSM document: a proxy page, a captive portal,
            # a rewritten error. Writing it out would reach netconvert as a
            # parse failure and read as a broken area.
            last = "the server sent something that was not OpenStreetMap data"
            break
        remark = _remark_of(body)
        if remark:
            # Deterministic: asking again gets the same answer. Whether it is
            # worth splitting is the caller's decision, so the words go up.
            raise OverpassError(f"OVERPASS_REMARK: {remark}")
        report.bytes_downloaded += len(body)
        return body

    raise OverpassError(last or "the download server did not answer")


# =========================
# SPLITTING, WHEN THE SERVER SAYS SO
# =========================

def _quarters(bbox: tuple[float, float, float, float]):
    west, south, east, north = bbox
    mid_x = (west + east) / 2.0
    mid_y = (south + north) / 2.0
    return [
        (west, south, mid_x, mid_y), (mid_x, south, east, mid_y),
        (west, mid_y, mid_x, north), (mid_x, mid_y, east, north),
    ]


def _too_small_to_split(bbox: tuple[float, float, float, float]) -> bool:
    west, south, east, north = bbox
    return (east - west) < MIN_SPLIT_SPAN_DEG or (north - south) < MIN_SPLIT_SPAN_DEG


def _fetch_boxes(host: str, bbox, road_filter: str, session: requests.Session,
                 report: FetchReport, depth: int = 0,
                 query_for=road_query) -> list[bytes]:
    """This box, or its quarters if the server cannot manage it in one piece.

    query_for(bbox, road_filter) builds the query, so a quarter is asked the
    same question as the box it came from.
    """
    try:
        return [_one_request(host, query_for(bbox, road_filter), session, report)]
    except OverpassError as exc:
        said = str(exc)
        if not said.startswith("OVERPASS_REMARK:"):
            raise
        if depth >= MAX_SPLIT_DEPTH or _too_small_to_split(bbox):
            raise OverpassError(
                "This area is too large for the public OpenStreetMap download "
                "server, even split up.\n"
                f"The server said: {said[len('OVERPASS_REMARK:'):].strip()}\n"
                "A smaller area, or a narrower road type, will download.") from exc
        # The server named its own limit; quartering is the response to it.
        bodies: list[bytes] = []
        for quarter in _quarters(bbox):
            bodies.extend(_fetch_boxes(host, quarter, road_filter, session,
                                       report, depth + 1, query_for))
            # One request at a time, and a moment between them: the policy asks
            # for at most two in flight and a build is not a hurry.
            time.sleep(1.0)
        return bodies


# =========================
# EITHER HOST
# =========================

def _host_name(host: str) -> str:
    return host.split("//")[-1].split("/")[0]


def fetch_bodies(bbox, road_filter: str, session: requests.Session,
                 report: FetchReport, query_for=road_query) -> list[bytes]:
    """Every response for one area, from the primary host or else the fallback.

    Splits on the server's say-so, as _fetch_boxes does. Sets report.host,
    report.osm_base (the oldest across boxes) and a note when the fallback
    answered. Raises OverpassError when neither host will.
    """
    problems: list[str] = []
    for index, host in enumerate((PRIMARY, FALLBACK)):
        try:
            bodies = _fetch_boxes(host, bbox, road_filter, session, report,
                                  query_for=query_for)
        except OverpassError as exc:
            problems.append(f"{_host_name(host)}: {exc}")
            if "too large for the public" in str(exc):
                raise
            continue
        report.host = _host_name(host)
        bases = sorted(b for b in (_osm_base_of(body) for body in bodies) if b)
        report.osm_base = bases[0] if bases else ""
        if index > 0:
            report.notes.append(
                f"the main download server would not answer, so this came "
                f"from {report.host}, which can be days behind")
        return bodies
    raise OverpassError(
        "OpenStreetMap's download server did not answer this request.\n"
        "This is a problem at their end, not with the area you asked for.\n"
        "Wait a minute and try the same request again.\n  "
        + "\n  ".join(problems))


# =========================
# PUTTING THE PIECES TOGETHER
# =========================

def _osm_base_of(body: bytes) -> str:
    found = re.search(rb'osm_base="([^"]+)"', body[:4000])
    return found.group(1).decode("ascii", "replace") if found else ""


def write_merged(bodies: list[bytes], osm_path: str) -> int:
    """One OSM file from one or more responses, keeping each element once.

    A single response is written through untouched - that is the ordinary case,
    and re-serialising tens of megabytes to change nothing would be work for
    its own sake.

    Ways on a split boundary come back whole from every box that touches them,
    so the same id arrives more than once. They are identical copies, and one
    of each is what an OSM file means.

    A merged file keeps the date its data is from. Each box names its own
    osm_base, and the boxes are asked one after another, so they can differ by
    a minute; the oldest is the one every element in the file is at least as
    new as. Before 2026-09-17 the merged header had no meta line at all, so a
    split download could not say when it was from.
    """
    if len(bodies) == 1:
        with open(osm_path, "wb") as handle:
            handle.write(bodies[0])
        return _rough_element_count(bodies[0])

    bases = sorted(base for base in (_osm_base_of(body) for body in bodies) if base)
    seen: set[tuple[str, str]] = set()
    written = 0
    with open(osm_path, "w", encoding="utf-8") as handle:
        handle.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        handle.write('<osm version="0.6" generator="SUMOtoRoadRunner via Overpass API">\n')
        if bases:
            handle.write(f'<meta osm_base="{bases[0]}"/>\n')
        # Nodes first, then ways, then relations: a way may only reference a
        # node the file already carries, and netconvert reads the whole file
        # before resolving, but writing it in order keeps the file readable.
        for kind in ("node", "way", "relation"):
            for body in bodies:
                for element in _elements_of(body, kind):
                    key = (kind, element.get("id") or "")
                    if key in seen:
                        continue
                    seen.add(key)
                    handle.write(ET.tostring(element, encoding="unicode"))
                    handle.write("\n")
                    written += 1
        handle.write("</osm>\n")
    return written


def _elements_of(body: bytes, kind: str):
    """Stream one kind of element out of a response without holding the rest."""
    import io

    for _event, element in ET.iterparse(io.BytesIO(body), events=("end",)):
        if element.tag == kind:
            yield element
        if element.tag in ("node", "way", "relation"):
            element.clear()


def _rough_element_count(body: bytes) -> int:
    """How many elements a response holds, near enough to tell empty from not.

    The only question asked of this is whether the area came back with anything
    in it. Parsing hundreds of megabytes a second time to answer it would cost
    more than the download did; counting opening tags cannot be wrong about
    zero, and nothing here needs it to be exact about the rest.
    """
    return (body.count(b"<node ") + body.count(b"<way ")
            + body.count(b"<relation "))


# =========================
# THE CACHE
# =========================

def _cache_path(cache_dir: str, query: str) -> str:
    digest = hashlib.sha1(query.encode("utf-8")).hexdigest()
    return os.path.join(cache_dir, f"overpass_{digest}.osm.xml")


# =========================
# WHAT THE BUILD CALLS
# =========================

def fetch_osm(bbox: tuple[float, float, float, float], road_filter: str,
              osm_path: str, *, cache_dir: str | None = None,
              session: requests.Session | None = None) -> FetchReport:
    """Download the roads in a bbox and write them to osm_path as OSM XML.

    Raises OverpassEmpty when the area holds none of the roads asked for, and
    OverpassError with a readable reason for anything else.
    """
    report = FetchReport(host=PRIMARY.split("//")[-1].split("/")[0])
    started = time.perf_counter()
    own_session = session is None
    session = session or requests.Session()

    query = road_query(bbox, road_filter)
    cached = _cache_path(cache_dir, query) if cache_dir else ""
    if cached and os.path.isfile(cached) and os.path.getsize(cached) > 0:
        with open(cached, "rb") as handle:
            body = handle.read()
        report.from_cache = True
        report.queries = 0
        report.bytes_downloaded = len(body)
        report.osm_base = _osm_base_of(body)
        report.seconds = time.perf_counter() - started
        count = write_merged([body], osm_path)
        if count == 0:
            raise OverpassEmpty("no roads in this area")
        return report

    try:
        bodies = fetch_bodies(bbox, road_filter, session, report)
        report.boxes = len(bodies)
        count = write_merged(bodies, osm_path)
        report.seconds = time.perf_counter() - started

        if count == 0:
            try:
                os.remove(osm_path)
            except OSError:
                pass
            raise OverpassEmpty("no roads in this area")

        # Only worth caching what came back whole and useful.
        if cached and len(bodies) == 1:
            try:
                os.makedirs(cache_dir, exist_ok=True)
                with open(cached, "wb") as handle:
                    handle.write(bodies[0])
            except OSError:
                pass
        return report
    finally:
        if own_session:
            session.close()
