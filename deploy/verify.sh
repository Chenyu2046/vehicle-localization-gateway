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
    docker run --rm --init --network none --shm-size 256m --cpus 2 --memory 4g \
        -e VLG_STRICT_AUDIT=1 --cap-drop ALL --security-opt no-new-privileges \
        --user "$(id -u):$(id -g)" --mount "type=bind,source=$out,target=/evidence" \
        "$image" python3 "$@"
}
run tools/check_limits.py --out /evidence/runtime-limits.json
run tools/benchmark.py --scenario smoke --repeats "$repeats" --out /evidence/smoke
run tools/benchmark.py --scenario smoke --restart kill --repeats "$repeats" --out /evidence/kill
run tools/health_smoke.py --out /evidence/health
run tools/health_late_join.py --out /evidence/health-late
run tools/benchmark.py --scenario pressure --rate 1000 --count 3000 --slow-ms 25 \
    --repeats "$repeats" --out /evidence/pressure
run tools/benchmark.py --scenario pressure --axis consumer --rate 50 --count 80 --slow-ms 225 \
    --repeats "$repeats" --out /evidence/consumer
run tools/benchmark.py --scenario pressure --axis slow-depth --rate 1000 --count 3000 --slow-ms 25 \
    --repeats "$repeats" --out /evidence/slow-depth
# Rebuild the verdict from the actual raw rows and resource preflight.
run tools/audit_suite.py /evidence > "$out/audit-suite.json"
echo "PASS: independent audit rechecked all five batches, cgroup limits and DDS health"

# Real routed endpoints and consumers; each experiment persists independent
# raw ledgers. Fail fast, while retaining any previous raw samples for diagnosis.
for arm in single dual; do
    run tools/routed_run.py --bin-dir build --experiment kill --policy "$arm" --duration 1.5 --out "/evidence/ha-kill-$arm"
done
for arm in immediate hysteresis; do
    run tools/routed_run.py --bin-dir build --experiment flap --policy "$arm" --duration 4.5 --out "/evidence/ha-flap-$arm"
done

# One quick CI pair; the lab acceptance report separately requires five pairs.
run tools/benchmark.py --axis noisy-neighbor --bin-dir build --repeats 1 --telemetry-hz 4000 \
    --duration 2 --out /evidence/noisy-neighbor
run tools/benchmark.py --axis noisy-neighbor --check-only --repeats 1 \
    --out /evidence/noisy-neighbor > "$out/noisy-neighbor-audit.json"
