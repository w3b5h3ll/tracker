#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

COMMAND="${1:-serve}"
CONFIG="${2:-config.yaml}"
PID_FILE="${PID_FILE:-$PWD/.creator-tracker-web.pid}"
LOG_DIR="${LOG_DIR:-$PWD/logs}"
LOG_FILE="${LOG_FILE:-$LOG_DIR/web.log}"

if [[ "$COMMAND" == *.yaml || "$COMMAND" == *.yml ]]; then
  CONFIG="$COMMAND"
  COMMAND="serve"
fi

ensure_runtime() {
  if [ ! -d ".venv" ]; then
    python3 -m venv .venv
  fi

  source .venv/bin/activate

  if ! python -c "import creator_tracker.web" >/dev/null 2>&1 || [ ! -x ".venv/bin/creator-tracker-web" ]; then
    pip install -e .
  fi

  export PREFECT_HOME="${PREFECT_HOME:-$PWD/.prefect}"
  export PREFECT_MEMO_STORE_PATH="${PREFECT_MEMO_STORE_PATH:-$PREFECT_HOME/memo_store.toml}"
  export PREFECT_SERVER_ANALYTICS_ENABLED="${PREFECT_SERVER_ANALYTICS_ENABLED:-false}"
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" >/dev/null 2>&1
}

start() {
  ensure_runtime

  if is_running; then
    echo "Creator Tracker web is already running: pid $(cat "$PID_FILE")"
    exit 0
  fi

  mkdir -p "$LOG_DIR"
  nohup "$PWD/.venv/bin/creator-tracker-web" --config "$CONFIG" >>"$LOG_FILE" 2>&1 &
  echo "$!" >"$PID_FILE"
  echo "Creator Tracker web started: pid $(cat "$PID_FILE")"
  echo "Log: $LOG_FILE"
}

stop() {
  if ! [ -f "$PID_FILE" ]; then
    echo "Creator Tracker web is not running: missing pid file"
    exit 0
  fi

  pid="$(cat "$PID_FILE")"
  if ! kill -0 "$pid" >/dev/null 2>&1; then
    rm -f "$PID_FILE"
    echo "Creator Tracker web is not running"
    exit 0
  fi

  kill "$pid"
  for _ in $(seq 1 20); do
    if ! kill -0 "$pid" >/dev/null 2>&1; then
      rm -f "$PID_FILE"
      echo "Creator Tracker web stopped"
      exit 0
    fi
    sleep 0.25
  done

  kill -9 "$pid" >/dev/null 2>&1 || true
  rm -f "$PID_FILE"
  echo "Creator Tracker web stopped forcefully"
}

status() {
  if is_running; then
    echo "Creator Tracker web is running: pid $(cat "$PID_FILE")"
  else
    echo "Creator Tracker web is stopped"
  fi
}

case "$COMMAND" in
  start)
    start
    ;;
  stop)
    stop
    ;;
  restart)
    stop
    start
    ;;
  status)
    status
    ;;
  serve)
    ensure_runtime
    exec creator-tracker-web --config "$CONFIG"
    ;;
  *)
    echo "Usage: $0 [serve|start|stop|restart|status] [config.yaml]"
    exit 1
    ;;
esac
