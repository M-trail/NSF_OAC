"""
File: simulation/rr_proto.py

Purpose:
- RoadRunner Scenario's simulation API (gRPC on port 35706, cosim_api.proto)
  from Python. RoadRunner installs its .proto files beside itself
  (bin/win64/Proto, 55 files in R2026b); they are compiled once with
  grpcio-tools into temp/rr_proto_<release>/ the first time a simulation needs
  them, and imported from there. Compiling from the installed RoadRunner rather
  than keeping generated code keeps the messages the same as the RoadRunner
  that runs.

Main Functions:
- load(): the compiled modules cosim_pb2, cosim_api_pb2_grpc, actor_pb2.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

from ..generation.roadrunner import api
from ..shared.paths import get_project_root

COSIM_PORT = 35706
_loaded: types.SimpleNamespace | None = None


class ProtoError(RuntimeError):
    pass


def proto_dir() -> Path:
    return api.bin_dir() / "Proto"


def compiled_dir() -> Path:
    release = next((part for part in api.bin_dir().parts if part.upper().startswith("R20")), "R")
    return Path(get_project_root()) / "temp" / f"rr_proto_{release}"


def compile_protos(source: Path, target: Path) -> int:
    """Every .proto under SOURCE compiled into TARGET (messages and gRPC stubs). Returns how many."""
    try:
        import grpc_tools
        from grpc_tools import protoc
    except ImportError as exc:
        raise ProtoError("grpcio-tools is not installed: run SUMOtoRoadRunner_Web.bat again (it installs "
                         "requirements.txt), or pip install grpcio grpcio-tools protobuf") from exc
    protos = sorted(p.relative_to(source).as_posix() for p in source.rglob("*.proto"))
    if not protos:
        raise ProtoError(f"RoadRunner's .proto files are not in {source}")
    target.mkdir(parents=True, exist_ok=True)
    include = Path(grpc_tools.__file__).parent / "_proto"
    code = protoc.main(["grpc_tools.protoc", f"-I{source}", f"-I{include}", f"--python_out={target}",
                        f"--grpc_python_out={target}", *protos])
    if code != 0:
        raise ProtoError(f"compiling RoadRunner's protos from {source} failed (protoc exit {code})")
    return len(protos)


def load() -> types.SimpleNamespace:
    global _loaded
    if _loaded is not None:
        return _loaded
    target = compiled_dir()
    marker = target / "compiled.txt"
    if not marker.is_file():
        count = compile_protos(proto_dir(), target)
        marker.write_text(f"{count} protos from {proto_dir()}\n", encoding="utf-8")
    if str(target) not in sys.path:
        sys.path.insert(0, str(target))
    try:
        from mathworks.scenario.simulation import actor_pb2, cosim_api_pb2_grpc, cosim_pb2  # type: ignore
    except ImportError as exc:
        raise ProtoError(f"RoadRunner's compiled protos in {target} could not be imported ({exc}); delete that "
                         "folder to compile them again") from exc
    _loaded = types.SimpleNamespace(actor_pb2=actor_pb2, cosim_api_pb2_grpc=cosim_api_pb2_grpc, cosim_pb2=cosim_pb2)
    return _loaded


def channel(timeout: float = 60.0):
    """A gRPC channel to RoadRunner Scenario's simulation API, ready."""
    import grpc

    ch = grpc.insecure_channel(f"localhost:{COSIM_PORT}")
    grpc.channel_ready_future(ch).result(timeout=timeout)
    return ch


__all__ = ["load", "channel", "ProtoError", "COSIM_PORT"]
