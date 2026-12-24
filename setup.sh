#!/usr/bin/env bash
# Run INSIDE the rented Linux/NVIDIA instance. Never provisions cloud resources.
set -euo pipefail
TASK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
H3_ROOT="${H3_ROOT:-/workspace/h3}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ "$(uname -s)" != Linux ]]; then
  echo 'This installer is for Linux/NVIDIA only; do not run it on the Mac.' >&2
  exit 1
fi
for tool in git nvidia-smi; do
  command -v "$tool" >/dev/null || { echo "Missing: $tool" >&2; exit 1; }
done
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 12), "Use Python 3.12 or 3.13"'
mkdir -p "$H3_ROOT/logs"
nvidia-smi > "$H3_ROOT/logs/nvidia-smi.txt"
COMFY_REF="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["comfy_commit"])' "$TASK_DIR/sources.lock.json")"
COMFY_DIR="$H3_ROOT/ComfyUI"
if [[ ! -d "$COMFY_DIR" ]]; then
  git init "$COMFY_DIR"
  git -C "$COMFY_DIR" remote add origin https://github.com/Comfy-Org/ComfyUI.git
  git -C "$COMFY_DIR" fetch --depth 1 origin "$COMFY_REF"
  git -C "$COMFY_DIR" checkout --detach FETCH_HEAD
elif [[ "$(git -C "$COMFY_DIR" rev-parse HEAD)" != "$COMFY_REF" ]]; then
  echo 'Existing ComfyUI has a different revision. Choose a new H3_ROOT; no files were reset.' >&2
  exit 1
fi
if [[ -n "$(git -C "$COMFY_DIR" diff --name-only HEAD)" ]]; then
  echo 'Existing ComfyUI has tracked modifications. Use a clean, separate H3_ROOT.' >&2
  exit 1
fi
"$PYTHON_BIN" -m venv "$H3_ROOT/venv"
H3_PY="$H3_ROOT/venv/bin/python"
"$H3_PY" -m pip install --no-cache-dir --upgrade pip
# Stable CUDA 13.0 wheels, as recommended by the reviewed ComfyUI README.
"$H3_PY" -m pip install --no-cache-dir torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu130
"$H3_PY" -m pip install --no-cache-dir -r "$COMFY_DIR/requirements.txt" huggingface_hub
"$H3_PY" -m pip check
"$H3_PY" - <<'PY'
import torch
assert torch.cuda.is_available(), 'CUDA unavailable; check host driver and container GPU passthrough'
assert torch.version.cuda and int(torch.version.cuda.split('.')[0]) >= 13, 'CUDA 13+ build required by this recipe'
x = torch.ones((32, 32), device='cuda')
assert torch.isfinite(x @ x).all().item()
print('CUDA probe OK:', torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0))
PY
"$H3_PY" -m pip freeze > "$H3_ROOT/logs/pip-freeze.txt"
cp "$TASK_DIR/sources.lock.json" "$H3_ROOT/logs/sources.lock.json"
printf 'Installed at %s. Models have NOT been downloaded.\n' "$H3_ROOT"
printf 'Next: %s %s/h3.py models --comfy-dir %s --download\n' "$H3_PY" "$TASK_DIR" "$COMFY_DIR"
