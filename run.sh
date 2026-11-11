#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x .venv/bin/uvicorn ]]; then
  echo "Missing .venv. Create it with:"
  echo "  python3.13 -m venv .venv"
  echo "  .venv/bin/pip install fastapi 'uvicorn[standard]' pydantic-settings beautifulsoup4 pyyaml httpx pytest pytest-asyncio"
  exit 1
fi

cp -n config/egresses.example.yaml config/egresses.yaml 2>/dev/null || true
exec .venv/bin/uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
