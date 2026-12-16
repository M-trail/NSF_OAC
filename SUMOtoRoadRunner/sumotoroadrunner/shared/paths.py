"""
File: shared/paths.py

Purpose:
- Where things are: the project folder, output/, safe file names, and
  SUMO's own programs.
"""

from __future__ import annotations

import os
import re
import unicodedata


# =========================
# PATH / FILE HELPERS
# =========================

def safe_name(name: str) -> str:
    """A file-name token of ASCII letters, digits and underscores.

    SUMO's tools read their arguments in the Windows code page, and a character
    the code page has no byte for reaches them as "?", which no file name may
    hold. A word character is any letter, Hangul too, and Nominatim writes some
    into an English address - Seoul Station is "Seoul Station, 지하2, Sejong-daero,
    ..." - so on a machine with code page 1252 netconvert was handed
    "..._Seoul_Station_??2_..." and
    stopped with "Could not build output file ... (Invalid argument)". Python had
    written the .osm.xml under the real name without complaint, so only the
    conversion failed. Accents are kept as their letters ("Montréal" is
    "Montreal"); anything else outside ASCII is dropped.
    """
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    name = name.replace(",", "").replace(" ", "_")
    name = re.sub(r"[^A-Za-z0-9_]", "", name)
    # A dropped word leaves its two underscores behind: "Seoul, 서울, South Korea".
    return re.sub(r"_+", "_", name).strip("_")


def get_project_root() -> str:
    """Return the project folder that contains the sumotoroadrunner package."""
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))


def get_default_out_dir() -> str:
    """Return the project output folder used for all generated network files."""
    out_dir = os.path.join(get_project_root(), "output")
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def ensure_out_dir(out_dir: str | None) -> str:
    if out_dir is None:
        out_dir = get_default_out_dir()
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def get_sumo_paths(sumo_home: str | None = None) -> tuple[str, str]:
    if sumo_home is None:
        sumo_home = os.environ.get("SUMO_HOME")
    possible_paths = [
        sumo_home,
        r"C:\Program Files\Eclipse\Sumo",
        r"C:\Program Files (x86)\Eclipse\Sumo",
    ]
    for path in possible_paths:
        if not path:
            continue
        netconvert = os.path.join(path, "bin", "netconvert.exe")
        sumo_gui = os.path.join(path, "bin", "sumo-gui.exe")
        if os.path.exists(netconvert) and os.path.exists(sumo_gui):
            return netconvert, sumo_gui
    raise FileNotFoundError(
        "SUMO installation not found.\n"
        "Please install SUMO or set the SUMO_HOME environment variable."
    )
