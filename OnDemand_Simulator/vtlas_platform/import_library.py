#!/usr/bin/env python3
"""Register the batch-generated library clips as stored runs.

Each valid clip from generate_videos.py (scenarios.yaml matrix) is re-encoded
to browser-playable H.264 and entered in the cache under the parameters it was
simulated with: its weather, traffic tier and camera, a SUMO-driven ego, and
dry friction. Clips shorter than LIBRARY_MIN_DURATION_S (the broken 3-frame
renders) are skipped, so those combinations get simulated on demand.

    python3 import_library.py [--src DIR] [--limit N] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
import params as P  # noqa: E402
import store  # noqa: E402
import transcode  # noqa: E402


def check_tiers_match_yaml() -> None:
    try:
        import yaml
    except ImportError:
        return
    cfg = yaml.safe_load((config.GENERATOR_DIR / "scenarios.yaml").read_text())
    for row in cfg["matrix"]["tiers"]:
        mine = P.TRAFFIC_TIERS[row["tier"]]
        if (mine["traffic_scale"], mine["extra_vehicles"]) != (row["traffic_scale"], row["extra_vehicles"]):
            sys.exit(f"params.TRAFFIC_TIERS[{row['tier']}] disagrees with scenarios.yaml")


def parse_name(path: Path):
    # Town04__snow_like__scale3.2__chase__snow_like__heavy__pack_a.mp4
    bits = path.stem.split("__")
    if len(bits) != 7 or bits[0] != P.TOWN:
        return None
    _, weather, _scale, camera, _w2, tier, _pack = bits
    return {"weather": weather, "traffic": tier, "camera": camera,
            "vehicle": "traffic", "friction": 1.0, "speed_pct": 100}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", default=str(config.GENERATOR_DIR / "output"))
    ap.add_argument("--limit", type=int, default=0, help="stop after N imports")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    check_tiers_match_yaml()
    config.ensure_dirs()
    store.init()
    files = sorted(Path(args.src).rglob("*.mp4"))
    stats = {"imported": 0, "already": 0, "too_short": 0, "unparsed": 0, "failed": 0}
    t0 = time.time()
    for f in files:
        raw = parse_name(f)
        if raw is None:
            stats["unparsed"] += 1
            continue
        try:
            prm = P.normalize(raw)
        except ValueError as exc:
            print(f"skip {f.name}: {exc}")
            stats["unparsed"] += 1
            continue
        key = P.cache_key(prm)
        if store.get_video(key) is not None:
            stats["already"] += 1
            continue
        info = transcode.probe(f)
        if info is None or info["duration_s"] < config.LIBRARY_MIN_DURATION_S:
            stats["too_short"] += 1
            continue
        if args.dry_run:
            stats["imported"] += 1
            continue
        dst = config.VIDEO_DIR / f"{key}.mp4"
        try:
            enc = transcode.to_browser_mp4(f, dst, nice=True)
            out = transcode.probe(dst)
            if out is None or out["codec"] != "h264":
                raise RuntimeError("output is not H.264")
        except Exception as exc:
            print(f"FAILED {f.name}: {exc}")
            stats["failed"] += 1
            continue
        store.add_video(key, prm, dst.name, "library", simulated_at=f.stat().st_mtime,
                        duration_s=out["duration_s"], origin=str(f))
        stats["imported"] += 1
        print(f"[{stats['imported']}] {f.name} -> {dst.name} ({out['duration_s']:.0f}s, {enc}, "
              f"{dst.stat().st_size / 1e6:.1f} MB, {time.time() - t0:.0f}s elapsed)", flush=True)
        if args.limit and stats["imported"] >= args.limit:
            break
    print("summary:", stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
