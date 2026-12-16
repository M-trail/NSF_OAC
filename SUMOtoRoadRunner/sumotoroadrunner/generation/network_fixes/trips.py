"""
File: generation/network_fixes/trips.py

Purpose:
- The trip check the steps that change where traffic can go are held to (lane
  counts, link moves, junction joins, lanes from the OSM arrows): around each changed place,
  every trip of up to TRIP_M between roads left exactly as they were must
  still exist within TRIP_SLACK_M, and none may be new. It is the ramp fix's
  own check (ramp_merge.py), asked place by place, so a change that fails it
  can be put back on its own.
"""

from __future__ import annotations

from . import ramp_merge as R

_loaded: dict[str, dict] = {}


def _before(path: str) -> dict:
    """The network a check compares against, read once: it does not change between rounds."""
    if path not in _loaded:
        _loaded[path] = R._load_net(path)
    return _loaded[path]


def changed_places(before_path: str, after_path: str, places: dict[str, list[str]],
                   ruled_out: set[tuple[str, str]] | frozenset = frozenset()) -> dict[str, tuple[int, int]]:
    """{place: (trips lost, trips new)} for places given as {name: [junction of the before network]}.

    A joined cluster's junction is found from any of its members' names. The after network is read
    afresh every time, because the steps convert into the same file round after round. The turns in
    ruled_out ((from edge, to edge), which the OSM forbids) are taken out of the before network, so a
    trip that needed one is not counted as lost.
    """
    from collections import defaultdict

    from shapely.geometry import Point

    before, after = _before(before_path), R._load_net(after_path)
    if ruled_out:
        before = dict(before, next=defaultdict(set, {e: {t for t in ts if (e, t) not in ruled_out}
                                                     for e, ts in before["next"].items()}))
    stable = {e for e, v in before["edges"].items()
              if e in after["edges"] and after["edges"][e]["shapes"] == v["shapes"]}
    result = {}
    for name, junctions in places.items():
        points = []
        for j in junctions:
            points += [Point(v[1:]) for k, v in before["junctions"].items() if k == j or j in k.split("_")]
        if not points:
            result[name] = (0, 0)
            continue
        near = [e for e in sorted(stable) if min(before["edges"][e]["line"].distance(p) for p in points) <= R.NEAR_M]
        lost = new = 0
        for start in near:
            for first, second, label in ((before, after, "lost"), (after, before, "new")):
                reached, _ = R._within(first, start, R.TRIP_M)
                wide, _ = R._within(second, start, R.TRIP_SLACK_M)
                count = sum(1 for t in reached if t in stable and t != start and t not in wide)
                if label == "lost":
                    lost += count
                else:
                    new += count
        result[name] = (lost, new)
    return result


def forget() -> None:
    """Drop the networks read so far; a build reads its own."""
    _loaded.clear()
