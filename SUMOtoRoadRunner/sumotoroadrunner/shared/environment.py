"""
File: shared/environment.py

Purpose:
- Checks the computer before SUMOtoRoadRunner starts, and reports the result on the page.
- Missing Python packages are installed with pip.
- A missing SUMO is installed with winget when possible.

Notes:
- Python itself is handled by SUMOtoRoadRunner.bat, because Python is needed
  before this module can run.
- RoadRunner is not checked here: it is needed only when a build or a simulation
  uses it, and generation/roadrunner/api.py says what is missing at that point.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from typing import List, Tuple

REQUIRED_PACKAGES = ["requests", "shapely"]

DEFAULT_SUMO_HOME = r"C:\Program Files (x86)\Eclipse\Sumo"


def _print_section(title: str) -> None:
    print(f"\n[Environment Setup] {title}")


def _run_quiet(cmd: list[str], timeout: int | None = None) -> bool:
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            # Quiet means quiet: no output, and no window either.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0
    except Exception:
        return False


def _run_visible(cmd: list[str], timeout: int | None = None) -> bool:
    try:
        result = subprocess.run(cmd, timeout=timeout)
        return result.returncode == 0
    except Exception:
        return False


def _winget_available() -> bool:
    return shutil.which("winget") is not None


def _winget_install(package_id: str, label: str) -> bool:
    if not _winget_available():
        print(f"  {label:<16}: FAILED")
        print("  Reason          : winget was not found")
        return False

    print(f"  {label:<16}: installing with winget...")
    print("  Note            : approve Windows permission prompts if they appear")
    cmd = [
        "winget",
        "install",
        "--id",
        package_id,
        "-e",
        "--source",
        "winget",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    return _run_visible(cmd, timeout=None)


def _append_existing_path(path: str) -> None:
    if os.path.isdir(path):
        current = os.environ.get("PATH", "")
        if path.lower() not in current.lower():
            os.environ["PATH"] = path + os.pathsep + current


def refresh_tool_paths() -> None:
    # SUMO default winget/MSI path.
    _append_existing_path(os.path.join(DEFAULT_SUMO_HOME, "bin"))


def check_python_packages() -> List[str]:
    missing: List[str] = []
    for pkg in REQUIRED_PACKAGES:
        try:
            importlib.import_module(pkg)
        except ImportError:
            missing.append(pkg)
    return missing


def install_python_packages(packages: list[str]) -> bool:
    if not packages:
        print("  Python packages : OK")
        return True

    print(f"  Python packages : installing {', '.join(packages)}")
    ok = _run_quiet([sys.executable, "-m", "pip", "install", "--quiet", *packages])
    if not ok:
        print("  Python packages : FAILED")
        print(f"  Try manually    : {sys.executable} -m pip install {' '.join(packages)}")
        return False

    still_missing = check_python_packages()
    if still_missing:
        print(f"  Python packages : FAILED ({', '.join(still_missing)})")
        return False

    print("  Python packages : OK")
    return True


def get_expected_sumo_paths(sumo_home: str | None = None) -> Tuple[str, str, str]:
    if sumo_home is None:
        sumo_home = os.environ.get("SUMO_HOME") or DEFAULT_SUMO_HOME

    netconvert = os.path.join(sumo_home, "bin", "netconvert.exe")
    sumo_gui = os.path.join(sumo_home, "bin", "sumo-gui.exe")
    return sumo_home, netconvert, sumo_gui


def install_sumo_if_missing() -> bool:
    ok = _winget_install("Eclipse.SUMO", "SUMO")
    refresh_tool_paths()

    if ok:
        # Make SUMO_HOME available in the current process immediately.
        if os.path.isdir(DEFAULT_SUMO_HOME):
            os.environ["SUMO_HOME"] = DEFAULT_SUMO_HOME
        return True

    print("  Try manually    : winget install --id Eclipse.SUMO -e")
    return False


def check_sumo_installation(sumo_home: str | None = None) -> bool:
    resolved_home, netconvert, sumo_gui = get_expected_sumo_paths(sumo_home)
    ok = os.path.exists(netconvert) and os.path.exists(sumo_gui)
    if ok:
        print(f"  SUMO            : OK ({resolved_home})")
        return True

    print("  SUMO            : not found; installing...")
    if install_sumo_if_missing():
        resolved_home, netconvert, sumo_gui = get_expected_sumo_paths(sumo_home)
        ok = os.path.exists(netconvert) and os.path.exists(sumo_gui)
        if ok:
            print(f"  SUMO            : OK ({resolved_home})")
            return True

    print("  SUMO            : FAILED")
    print(f"  Checked path    : {resolved_home}")
    print("  Fix             : install SUMO or set SUMO_HOME")
    return False


def check_environment(sumo_home: str | None = None) -> bool:
    _print_section("Checking required tools")
    refresh_tool_paths()

    python_ok = install_python_packages(check_python_packages())
    sumo_ok = check_sumo_installation(sumo_home)

    if python_ok and sumo_ok:
        print("  Result          : READY\n")
        return True

    print("  Result          : NOT READY")
    print("  Please fix the failed item above and run again.\n")
    return False
