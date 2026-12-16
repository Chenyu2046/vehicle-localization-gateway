#!/usr/bin/env bash
# Run inside an isolated container, with synthetic data only. No host networking.
set -euo pipefail
cd "$(dirname "$0")"/..
out=${1:-evidence}
repeats=${2:-5}
image="${VLG_IMAGE:-vlg:local}"
if [[ -e "$out" ]]; then
    echo "Output exists; choose a new directory to avoid mixing evidence: $out" >&2
    exit 2
fi
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd)
run() {
    docker run --rm --init --network none --shm-size 256m \
        --cap-drop ALL --security-opt no-new-privileges \
        --user "$(id -u):$(id -g)" --mount "type=bind,source=$out,target=/evidence" \
        "$image" python3 tools/benchmark.py --repeats "$repeats" "$@"
}
run --scenario smoke --out /evidence/smoke
run --scenario pressure --rate 1000 --count 3000 --slow-ms 25 --out /evidence/pressure
