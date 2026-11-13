#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load_env.sh
. ./scripts/load_env.sh

"${SINGBOX_BIN:?Set SINGBOX_BIN in .env}" check -c "${SINGBOX_CONFIG:?Set SINGBOX_CONFIG in .env}"
exec "${SINGBOX_BIN}" run -c "${SINGBOX_CONFIG}"
