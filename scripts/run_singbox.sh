#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

BIN="${SINGBOX_BIN:-$HOME/.local/share/v2rayN/bin/sing_box/sing-box}"
CONFIG="${SINGBOX_CONFIG:-config/singbox/sadra.json}"

"$BIN" check -c "$CONFIG"
exec "$BIN" run -c "$CONFIG"
