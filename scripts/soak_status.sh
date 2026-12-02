#!/usr/bin/env bash
# Print the latest soak run (24-48h stability test) and its last attempts.
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load_env.sh
. ./scripts/load_env.sh

exec .venv/bin/python scripts/soak.py --status "$@"
