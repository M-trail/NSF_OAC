"""ffprobe / ffmpeg helpers.

OpenCV writes MPEG-4 Part 2 ("mp4v"), which browsers do not play. Every clip
is re-encoded to H.264 + faststart before it is served. NVENC is tried first
because the server's CPU quota is ~4 cores shared by all users.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Dict, Optional


def probe(path: Path) -> Optional[Dict[str, float]]:
    """Return {'duration_s', 'frames', 'width', 'height', 'codec'} or None."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,width,height,nb_frames:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60, check=True).stdout
        info = json.loads(out)
        st = info["streams"][0]
        return {
            "duration_s": float(info["format"].get("duration", 0.0)),
            "frames": int(st.get("nb_frames", 0) or 0),
            "width": int(st.get("width", 0)),
            "height": int(st.get("height", 0)),
            "codec": st.get("codec_name", ""),
        }
    except Exception:
        return None


def to_browser_mp4(src: Path, dst: Path, nice: bool = False) -> str:
    """Encode ``src`` to H.264 at ``dst`` (atomic rename). Returns the encoder used."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp4")
    common_tail = ["-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(tmp)]
    attempts = [
        # Old preset names: ffmpeg 4.2 predates p1..p7, and newer builds still accept these.
        ("h264_nvenc", ["-c:v", "h264_nvenc", "-preset", "slow", "-rc", "vbr",
                        "-cq", "27", "-b:v", "0"]),
        ("libx264", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26"]),
    ]
    last_err = ""
    for name, enc in attempts:
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)] + enc + common_tail
        if nice:
            cmd = ["nice", "-n", "15"] + cmd
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, dst)
            return name
        last_err = proc.stderr.strip()[-500:]
        if tmp.exists():
            tmp.unlink()
    raise RuntimeError(f"ffmpeg failed: {last_err}")
