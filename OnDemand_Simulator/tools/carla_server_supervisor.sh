#!/usr/bin/env bash
# Keep a headless CARLA server alive on a given port: restart it whenever it exits.
#
#   usage: carla_server_supervisor.sh [PORT=2000] [LOGDIR=/tmp/carla_logs]
#   env:   CARLA_ROOT  CARLA checkout or packaged release (default ~/carla)
#          UE4_ROOT    Unreal Engine 4.26 (source builds only; default ~/UnrealEngine_4.26)
#          QUALITY     Epic | Low (default Epic)
#          MAP         startup map, e.g. /Game/Carla/Maps/Town04
#
# A packaged release (CarlaUE4.sh in CARLA_ROOT) is used when present;
# otherwise the source build is started through UE4Editor -game.
#
# Long runs with many spawn/destroy cycles can crash UE4 (e.g. "Assertion
# failed: MeshObject"); the restart loop plus the platform worker's retry make
# that cost at most one render.

set -uo pipefail

PORT="${1:-2000}"
LOGDIR="${2:-/tmp/carla_logs}"
CARLA_ROOT="${CARLA_ROOT:-$HOME/carla}"
UE4_ROOT="${UE4_ROOT:-$HOME/UnrealEngine_4.26}"
PROJECT="$CARLA_ROOT/Unreal/CarlaUE4/CarlaUE4.uproject"
# Epic is the default: Low has segfaulted on the first rendered frame with some
# NVIDIA drivers (FDistanceFieldVolumeTexture::IsValidDistanceFieldVolume), and
# recorded videos need Epic or roads and buildings render as untextured noise.
QUALITY="${QUALITY:-Epic}"
# Optional startup map, e.g. MAP=/Game/Carla/Maps/Town04. Empty loads the
# project default (Town10HD_Opt). Starting on the target map avoids loading
# Town10HD first and then switching with load_world().
MAP="${MAP:-}"

mkdir -p "$LOGDIR"
SUPLOG="$LOGDIR/supervisor_$PORT.log"

log() { echo "[$(date '+%H:%M:%S')] $*" | tee -a "$SUPLOG"; }

restarts=0
while true; do
  log "starting CARLA on port $PORT (restart #$restarts)"
  if [ -x "$CARLA_ROOT/CarlaUE4.sh" ]; then
    "$CARLA_ROOT/CarlaUE4.sh" ${MAP:+"$MAP"} \
        -RenderOffScreen -nosound -quality-level="$QUALITY" \
        -carla-rpc-port="$PORT" \
        >> "$LOGDIR/server_$PORT.log" 2>&1 &
  else
    DISPLAY="${CARLA_DISPLAY:-:1}" "$UE4_ROOT/Engine/Binaries/Linux/UE4Editor" "$PROJECT" ${MAP:+"$MAP"} \
        -vulkan -game -RenderOffScreen -nosound -quality-level="$QUALITY" \
        -carla-rpc-port="$PORT" \
        >> "$LOGDIR/server_$PORT.log" 2>&1 &
  fi
  pid=$!

  # Wait for the RPC port to accept connections before reporting readiness.
  for _ in $(seq 1 120); do
    if ss -lnt 2>/dev/null | grep -q ":$PORT "; then
      log "port $PORT is listening (pid $pid)"
      break
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
      log "server exited before opening the port"
      break
    fi
    sleep 1
  done

  wait "$pid"
  code=$?
  restarts=$((restarts + 1))
  log "server pid $pid exited with code $code; restarting in 5s"
  sleep 5
done
