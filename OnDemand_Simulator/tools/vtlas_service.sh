#!/usr/bin/env bash
# Run the whole on-demand simulator in the background, detached from the
# terminal (it keeps running after you log out):
#   CARLA (through carla_server_supervisor.sh), the render worker, the web
#   server and, with --tunnel, a Cloudflare quick tunnel that gives a public
#   https://<random>.trycloudflare.com address.
#
#   usage: vtlas_service.sh start [--tunnel] | stop | status
#
# Settings come from the environment or from vtlas_service.env next to this
# script (KEY=value lines):
#   PYTHON              Python with carla installed            (default: python3)
#   VTLAS_PLATFORM_DIR  the vtlas_platform folder              (default: ../vtlas_platform)
#   CARLA_SUPERVISOR    carla_server_supervisor.sh             (default: next to this script)
#   SKIP_CARLA=1        CARLA is started some other way
#   CARLA_PORT          CARLA RPC port                         (default: 2000)
#   MAP, QUALITY        passed to the supervisor               (default: Town04, Epic)
#   CLOUDFLARED         cloudflared binary                     (default: cloudflared on PATH)
#   WEB_PORT            web server port                        (default: 8765)
# plus everything the parts read: SUMO_HOME, CARLA_ROOT / CARLA_SUMO_DIR, VTLAS_*.
#
# A Cloudflare quick tunnel needs no account. Its address changes every time
# the tunnel starts, and Cloudflare offers it for testing without an uptime
# guarantee. For a permanent address use a named tunnel or a reverse proxy
# (see README.md).
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${VTLAS_SERVICE_ENV:-$HERE/vtlas_service.env}"
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi

PYTHON="${PYTHON:-python3}"
PLATFORM="${VTLAS_PLATFORM_DIR:-$HERE/../vtlas_platform}"
PLATFORM="$(cd "$PLATFORM" && pwd)"
SUPERVISOR="${CARLA_SUPERVISOR:-$HERE/carla_server_supervisor.sh}"
CARLA_PORT="${CARLA_PORT:-2000}"
WEB_PORT="${WEB_PORT:-8765}"
CLOUDFLARED="${CLOUDFLARED:-cloudflared}"
export MAP="${MAP:-/Game/Carla/Maps/Town04}" QUALITY="${QUALITY:-Epic}"
export VTLAS_CARLA_PORT="$CARLA_PORT" VTLAS_CARLA_PYTHON="${VTLAS_CARLA_PYTHON:-$PYTHON}"
RUN="${VTLAS_DATA:-$PLATFORM/data}/run"
mkdir -p "$RUN"

# start NAME COMMAND...: run detached in its own process group, log to $RUN/NAME.log
start_one() {
  local name="$1"; shift
  if running "$name"; then echo "$name: already running (pid $(cat "$RUN/$name.pid"))"; return; fi
  setsid nohup "$@" >> "$RUN/$name.log" 2>&1 < /dev/null &
  echo $! > "$RUN/$name.pid"
  echo "$name: started (pid $!)"
}

running() { [ -f "$RUN/$1.pid" ] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }

stop_one() {
  local name="$1"
  if running "$name"; then
    local pid; pid="$(cat "$RUN/$name.pid")"
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid"
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$pid" 2>/dev/null || true
    echo "$name: stopped"
  else
    echo "$name: not running"
  fi
  rm -f "$RUN/$name.pid"
}

tunnel_url() {
  grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$RUN/tunnel.log" 2>/dev/null | tail -1
}

case "${1:-}" in
  start)
    if [ "${SKIP_CARLA:-0}" != 1 ]; then
      start_one carla "$SUPERVISOR" "$CARLA_PORT" "$RUN/carla_logs"
    fi
    start_one worker bash -c "cd '$PLATFORM' && exec '$PYTHON' worker.py"
    start_one web bash -c "cd '$PLATFORM' && exec '$PYTHON' server.py --port '$WEB_PORT' --trust-proxy"
    if [ "${2:-}" = "--tunnel" ]; then
      : > "$RUN/tunnel.log"
      start_one tunnel "$CLOUDFLARED" tunnel --no-autoupdate --url "http://127.0.0.1:$WEB_PORT"
      for _ in $(seq 1 60); do [ -n "$(tunnel_url)" ] && break; sleep 1; done
      echo "public address: $(tunnel_url || true)"
    fi
    ;;
  stop)
    for name in tunnel web worker carla; do stop_one "$name"; done
    ;;
  status)
    for name in carla worker web tunnel; do
      if running "$name"; then echo "$name: running (pid $(cat "$RUN/$name.pid"))"; else echo "$name: stopped"; fi
    done
    if running tunnel; then echo "public address: $(tunnel_url)"; fi
    ;;
  *)
    echo "usage: $0 start [--tunnel] | stop | status" >&2; exit 2 ;;
esac
