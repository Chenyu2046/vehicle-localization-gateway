#!/usr/bin/env bash
# Run from a Docker host; do not expose vehicle, host network or hardware.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-architecture-evidence}
profile=${2:-full}
[[ "$profile" == quick || "$profile" == full ]] || { echo "profile must be quick or full" >&2; exit 2; }
[[ ! -e "$out" ]] || { echo "refusing to overwrite $out" >&2; exit 2; }
mkdir -p -- "$out";out=$(cd -- "$out" && pwd)
image=${VLG_IMAGE:-vlg:local}
run() {
  docker run --rm --init --network none --shm-size 256m --cpus 2 --memory 4g \
    --cap-drop ALL --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
    -e VLG_STRICT_AUDIT=1 -e ROS_DOMAIN_ID=88 --mount "type=bind,source=$out,target=/evidence" \
    "$image" "$@"
}
run python3 tools/check_limits.py --out /evidence/runtime-limits.json
# Keep deterministic interleaving evidence separate from ordinary gateway runs.
run python3 tests/pending_slot_test.py build --out /evidence/pending-slot
run python3 tests/inflight_provider_test.py build --out /evidence/sender-inflight
run python3 tools/qualification.py --profile "$profile" --out /evidence/run --bin-dir build
args=()
if [[ "$profile" == full ]]; then args+=(--require-margin); fi
run python3 tools/qualification.py --replay --out /evidence/run "${args[@]}" | tee "$out/replay-result.json"
