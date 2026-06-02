#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
  echo "Created .venv"
else
  echo ".venv already exists"
fi

source .venv/bin/activate
pip install -e .

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
else
  echo ".env already exists"
fi

if [ ! -f "config.yaml" ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml from config.example.yaml"
else
  echo "config.yaml already exists"
fi

cat <<'EOF'

Initialization complete.

Next steps:
1. Edit .env and fill in API keys/admin password.
2. Edit config.yaml if needed.
3. Start the web service:
   ./run-web.sh start
EOF
