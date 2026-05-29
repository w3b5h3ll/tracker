#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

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

creator-tracker-web --config "${1:-config.yaml}"
