#!/usr/bin/env bash
# Foreground process: use a second SSH terminal to submit requests.
set -euo pipefail
H3_ROOT="${H3_ROOT:-/workspace/h3}"
mkdir -p "$H3_ROOT/logs"
cd "$H3_ROOT/ComfyUI"
"$H3_ROOT/venv/bin/python" main.py \
  --listen 127.0.0.1 --port 8188 --disable-auto-launch \
  --disable-api-nodes --disable-all-custom-nodes --reserve-vram 2 \
  "$@" 2>&1 | tee "$H3_ROOT/logs/comfy-server-$(date -u +%Y%m%dT%H%M%SZ).log"
