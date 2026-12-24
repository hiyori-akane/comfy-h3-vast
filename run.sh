#!/usr/bin/env bash
# Run on the Mac. Search -> create -> setup -> generate -> retrieve -> destroy, in one go.
# The instance is destroyed on every exit path (success, error, Ctrl+C, timeout).
# Usage: bash run.sh [t2v] [i2v] [i2v-custom]   (default: t2v)
#   i2v-custom needs I2V_IMAGE and I2V_PROMPT (UTF-8 text file); I2V_WIDTH/I2V_HEIGHT/I2V_SECONDS optional.
set -euo pipefail
TASK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VASTAI="${VASTAI:-vastai}"
VAST_QUERY="${VAST_QUERY:-reliability>0.99 num_gpus=1 gpu_name=RTX_4090 inet_down>=1000 disk_space>=120 cpu_ram>=120 geolocation notin [CN,RU,KP,IR]}"
VAST_IMAGE="${VAST_IMAGE:-vastai/base-image:cuda-12.8.1-auto}"
VAST_DISK="${VAST_DISK:-120}"
MAX_MINUTES="${MAX_MINUTES:-120}"        # hard limit for the whole session
BOOT_MINUTES="${BOOT_MINUTES:-15}"       # give up if not running by then
EST_HOURS="${EST_HOURS:-0.25}"         # offer ranking: expected session length
EST_DOWNLOAD_GB="${EST_DOWNLOAD_GB:-52}"       # offer ranking: expected download (GB)
SSH_KEY="${SSH_KEY:-$HOME/.ssh/vast_h3}"
RB="${REMOTE_BASE:-/root/h3work}"        # vastai/base-image has no /workspace
MODES=("$@"); [[ ${#MODES[@]} -eq 0 ]] && MODES=(t2v)
for m in "${MODES[@]}"; do [[ $m == t2v || $m == i2v || $m == i2v-custom ]] || { echo "Unknown mode: $m" >&2; exit 2; }; done
if [[ " ${MODES[*]} " == *" i2v-custom "* ]]; then
  [[ -f ${I2V_IMAGE:-} && -f ${I2V_PROMPT:-} ]] || { echo "i2v-custom needs I2V_IMAGE and I2V_PROMPT files" >&2; exit 2; }
fi
for tool in "$VASTAI" jq rsync ssh python3; do command -v "$tool" >/dev/null || { echo "Missing: $tool" >&2; exit 1; }; done
[[ -f $SSH_KEY && -f $SSH_KEY.pub ]] || { echo "Missing SSH key: $SSH_KEY(.pub)" >&2; exit 1; }
# h3.py run needs official/ on the instance; complete it here, before anything is rented.
python3 "$TASK_DIR/h3.py" official || { echo "Could not prepare official/. No GPU was rented." >&2; exit 1; }

OUT="$TASK_DIR/runs/vast-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
exec > >(tee -a "$OUT/run.log") 2>&1
now() { date +%s; }
rundir() { [[ $1 == i2v-custom ]] && echo "$1" || echo "$1-official"; }
mark() { jq -n --arg k "$1" --argjson t "$(now)" '{event: $k, epoch: $t, jst: ($t | strflocaltime("%F %T"))}' -c >> "$OUT/timeline.jsonl"; echo "== $(date '+%T') $1"; }

INSTANCE_ID=""
destroy() {
  local rc=$?
  trap - EXIT INT TERM
  [[ -n $WATCHDOG_PID ]] && kill "$WATCHDOG_PID" 2>/dev/null || true
  if [[ -n $INSTANCE_ID ]]; then
    mark destroy
    for i in 1 2 3 4; do "$VASTAI" destroy instance "$INSTANCE_ID" -y && break; sleep $((2 ** i)); done
    sleep 5
    if "$VASTAI" show instances --raw | jq -e --argjson id "$INSTANCE_ID" 'any(.[]; .id == $id)' >/dev/null; then
      echo "!! Instance $INSTANCE_ID still exists. Destroy it manually: $VASTAI destroy instance $INSTANCE_ID" >&2
      rc=1
    else
      mark destroyed
    fi
    summarize || true
  fi
  echo "Output: $OUT (exit $rc)"
  exit "$rc"
}
WATCHDOG_PID=""
trap destroy EXIT
trap 'exit 130' INT TERM

summarize() {
  local execs='[]'
  [[ -f $OUT/executions.jsonl ]] && execs="$(jq -sc . "$OUT/executions.jsonl")"
  local net='{}'
  [[ -f $OUT/net.json ]] && net="$(cat "$OUT/net.json")"
  jq -s --argjson net "$net" --slurpfile inst "$OUT/instance.json" --argjson execs "$execs" --arg offer "${OFFER_ID:-}" '
    def span(a; b): if a and b then b - a else null end;
    (map({(.event): .epoch}) | add) as $t
    | ($inst[0].dph_total) as $dph
    | {
        offer_id: $offer, instance_id: $inst[0].id,
        gpu: $inst[0].gpu_name, geolocation: $inst[0].geolocation, dph_total: $dph,
        seconds: {
          boot: span($t.create; $t.running),
          setup: span($t.ssh_ready; $t.setup_done),
          download: span($t.setup_done; $t.download_done),
          comfy_start: span($t.download_done; $t.comfy_ready),
          generate: span($t.comfy_ready; $t.generate_done),
          retrieve: span($t.generate_done; $t.retrieved),
          total: span($t.create; $t.destroyed)
        },
        executions: $execs,
        net: ($net + {down_usd_per_gb: $inst[0].inet_down_cost, up_usd_per_gb: $inst[0].inet_up_cost}),
        cost_usd: (
          (span($t.create; $t.destroyed) as $s | if $s then $s / 3600 * $dph else null end) as $time
          | ((($net.rx_bytes // 0) / 1e9 * $inst[0].inet_down_cost) + (($net.tx_bytes // 0) / 1e9 * $inst[0].inet_up_cost)) as $xfer
          | {time: ($time | if . then . * 1000 | round / 1000 else null end), transfer: ($xfer * 1000 | round / 1000),
             total: (if $time then ($time + $xfer) * 1000 | round / 1000 else null end)})
      }' "$OUT/timeline.jsonl" | tee "$OUT/cost.json"
}

# 1. search
mark search
# Rank by expected session cost, not hourly price: ~52 GB is downloaded each time (models + pip).
"$VASTAI" search offers "$VAST_QUERY" -o dph --limit 30 --raw \
  | jq --argjson h "$EST_HOURS" --argjson gb "$EST_DOWNLOAD_GB" \
      'map(.est_usd = (.dph_total * $h + .inet_down_cost * $gb)) | sort_by(.est_usd)' > "$OUT/offers.json"
OFFER_ID="$(jq -er '.[0].id' "$OUT/offers.json")"
jq '.[0] | {id, gpu_name, geolocation, dph_total, inet_down_cost, est_usd, inet_down, reliability, cpu_ram, cuda_max_good}' "$OUT/offers.json"

# 2. create. onstart arms an in-instance self-destruct as a backstop for Mac disconnects.
SELF_DESTRUCT="(sleep $((MAX_MINUTES * 60 + 600)); curl -s -X DELETE -H \"Authorization: Bearer \$CONTAINER_API_KEY\" https://console.vast.ai/api/v0/instances/\$CONTAINER_ID/) >/root/self-destruct.log 2>&1 &"
mark create
"$VASTAI" create instance "$OFFER_ID" --image "$VAST_IMAGE" --disk "$VAST_DISK" \
  --ssh --direct --cancel-unavail --label issue51-h3 --onstart-cmd "$SELF_DESTRUCT" --raw > "$OUT/create.json"
INSTANCE_ID="$(jq -er '.new_contract' "$OUT/create.json")"
jq '.instance_api_key = "<REDACTED>"' "$OUT/create.json" > "$OUT/create.tmp" && mv "$OUT/create.tmp" "$OUT/create.json"
echo "instance: $INSTANCE_ID"
# Mac-side hard limit: kill this script (which destroys the instance) after MAX_MINUTES.
# Destroy directly: bash defers the TERM trap while a foreground ssh is running.
( sleep $((MAX_MINUTES * 60)); echo "!! MAX_MINUTES reached" >&2
  "$VASTAI" destroy instance "$INSTANCE_ID" -y; kill -TERM $$ ) & WATCHDOG_PID=$!

# 3. wait running
deadline=$(( $(now) + BOOT_MINUTES * 60 ))
until [[ "$("$VASTAI" show instance "$INSTANCE_ID" --raw | jq -r '.actual_status')" == running ]]; do
  (( $(now) < deadline )) || { echo "!! not running after ${BOOT_MINUTES}min" >&2; exit 1; }
  sleep 15
done
mark running
"$VASTAI" show instance "$INSTANCE_ID" --raw | jq 'del(.jupyter_token, .instance_api_key)' > "$OUT/instance.json"

# 4. ssh
"$VASTAI" attach ssh "$INSTANCE_ID" "$SSH_KEY.pub"
SSH_OPTS=(-i "$SSH_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=10 -o ServerAliveInterval=30)
# Try the direct endpoint (ssh-url) and the Vast proxy endpoint alternately.
proxy="$("$VASTAI" show instance "$INSTANCE_ID" --raw | jq -r '"\(.ssh_host):\(.ssh_port)"')"
tries=0
while :; do
  for ep in "$("$VASTAI" ssh-url "$INSTANCE_ID" | sed 's#^ssh://root@##')" "$proxy"; do
    SSH_HOST="${ep%:*}"; SSH_PORT="${ep##*:}"
    if err="$(ssh "${SSH_OPTS[@]}" -p "$SSH_PORT" "root@$SSH_HOST" true 2>&1)"; then break 2; fi
    (( tries++ % 6 == 0 )) && echo "ssh $SSH_HOST:$SSH_PORT not ready: ${err:0:200}"
  done
  (( $(now) < deadline + 300 )) || { echo "!! ssh not reachable" >&2; exit 1; }
  sleep 10
done
SSH_OPTS+=(-p "$SSH_PORT")
echo "ssh endpoint: $SSH_HOST:$SSH_PORT"
remote() { ssh "${SSH_OPTS[@]}" "root@$SSH_HOST" "RB=$RB; export H3_ROOT=$RB/h3; mkdir -p $RB; $*"; }
mark ssh_ready
remote 'cat /root/self-destruct.log 2>/dev/null; pgrep -f "sleep '$((MAX_MINUTES * 60 + 600))'" >/dev/null && echo "self-destruct armed" || echo "!! self-destruct NOT armed"'

# 5. setup
rsync -a --exclude runs --exclude __pycache__ -e "ssh ${SSH_OPTS[*]}" "$TASK_DIR/" "root@$SSH_HOST:$RB/comfy-h3/"
remote 'set -e; export DEBIAN_FRONTEND=noninteractive
  command -v git >/dev/null && python3 -c "import venv, ensurepip" 2>/dev/null && command -v ffprobe >/dev/null \
    || { apt-get update -qq && apt-get install -y -qq git python3-venv ffmpeg >/dev/null; }
  cd $RB/comfy-h3 && bash setup.sh'
mark setup_done

# 6. models
remote 'cd $RB/comfy-h3 && $RB/h3/venv/bin/python h3.py models --comfy-dir $RB/h3/ComfyUI --download'
mark download_done

# 7. ComfyUI in background
# Redirect the whole background subshell, or it keeps the ssh session open.
remote '(cd $RB/comfy-h3 && exec nohup bash start.sh) >$RB/h3/logs/start.out 2>&1 </dev/null &
  for i in $(seq 120); do curl -fsS http://127.0.0.1:8188/system_stats >/dev/null 2>&1 && exit 0; sleep 5; done
  tail -50 $RB/h3/logs/start.out; exit 1'
mark comfy_ready

# 8. generate
for m in "${MODES[@]}"; do
  if [[ $m == i2v-custom ]]; then
    remote "mkdir -p $RB/input"
    rsync -a -e "ssh ${SSH_OPTS[*]}" "$I2V_IMAGE" "root@$SSH_HOST:$RB/input/image.${I2V_IMAGE##*.}"
    rsync -a -e "ssh ${SSH_OPTS[*]}" "$I2V_PROMPT" "root@$SSH_HOST:$RB/input/prompt.txt"
    remote "cd $RB/comfy-h3 && $RB/h3/venv/bin/python h3.py run --mode i2v --image $RB/input/image.${I2V_IMAGE##*.} \
      --prompt-file $RB/input/prompt.txt --width ${I2V_WIDTH:-512} --height ${I2V_HEIGHT:-672} --seconds ${I2V_SECONDS:-5} \
      --run-dir runs/$m --submit"
  else
    remote "cd $RB/comfy-h3 && $RB/h3/venv/bin/python h3.py run --mode $m --run-dir runs/$m-official --submit"
  fi
  mark "generated_$m"
done
mark generate_done
# Container NIC counters (bytes) for the transfer fee.
remote '
  for d in /sys/class/net/*; do [ "${d##*/}" = lo ] && continue; echo "$(cat $d/statistics/rx_bytes) $(cat $d/statistics/tx_bytes)"; done' \
  | awk '{rx+=$1; tx+=$2} END {printf "{\"rx_bytes\": %d, \"tx_bytes\": %d}\n", rx, tx}' > "$OUT/net.json"

# 9. retrieve and verify
rsync -a -e "ssh ${SSH_OPTS[*]}" "root@$SSH_HOST:$RB/comfy-h3/runs/" "$OUT/runs/"
rsync -a -e "ssh ${SSH_OPTS[*]}" "root@$SSH_HOST:$RB/h3/logs/" "$OUT/logs/"
for m in "${MODES[@]}"; do
  ( cd "$OUT/runs/$(rundir "$m")" && jq -r '.files[] | "\(.sha256)  \(.path)"' result.json | shasum -a 256 -c - )
  # ComfyUI-side execution time (execution_start -> execution_success)
  jq --arg m "$m" '[.status.messages[] | {(.[0]): .[1].timestamp}] | add
    | {mode: $m, execution_seconds: ((.execution_success - .execution_start) / 1000)}' -c \
    "$OUT/runs/$(rundir "$m")/history.json" >> "$OUT/executions.jsonl"
done
mark retrieved
