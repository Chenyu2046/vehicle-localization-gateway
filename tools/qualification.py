#!/usr/bin/env python3
"""Run the architecture acceptance experiments on one isolated synthetic topology.
Replays never launch a process, modify a capture, or trust its saved verdict.
"""
import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import audit_batch, metrics_benchmark, neighbor_benchmark, routed_run
else:
    import audit_batch, metrics_benchmark, neighbor_benchmark, routed_run

HERE = Path(__file__).resolve().parent
ROLES = ("provider", "gateway", "listener")
CASES = [
    ("exp2-single", "kill", "single", "kill", "normal"),
    ("exp2-dual", "kill", "dual", "kill", "normal"),
    ("freeze", "kill", "dual", "freeze", "normal"),
    ("silence", "kill", "dual", "silence", "normal"),
    ("equal-epoch", "kill", "dual", "kill", "equal_epoch"),
    ("both-down", "kill", "dual", "kill", "both_down"),
    ("stale-backup", "kill", "dual", "kill", "expired_backup"),
    ("emergency", "kill", "dual", "kill", "emergency"),
    ("exp3-immediate", "flap", "immediate", "kill", "normal"),
    ("exp3-hysteresis", "flap", "hysteresis", "kill", "normal"),
]


def plan(profile):
    if profile not in ("quick", "full"):
        raise ValueError("unsupported profile")
    return {"schema": 1, "profile": profile, "pairs": 5 if profile == "full" else 1,
            "rates_hz": [1000, 4000, 8000] if profile == "full" else [4000],
            "neighbor_seconds": 3 if profile == "full" else 2,
            "metrics_margin_ms": 2, "scrape_hz": 20, "ha_seconds": 2, "flap_seconds": 4.5}


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")
    os.replace(tmp, path)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def collect(out, bin_dir, profile, domain):
    out.mkdir(parents=True, exist_ok=False)
    p = plan(profile)
    binaries = {r: hashlib.sha256((bin_dir / ("vlg_" + r)).read_bytes()).hexdigest() for r in ROLES}
    env = {**os.environ, "VLG_STRICT_AUDIT": "1"}
    p.update(binaries=binaries, domain=domain, host={"kernel": platform.release(),
             "machine": platform.machine(), "affinity": sorted(os.sched_getaffinity(0))},
             scope="same host, synthetic providers, real vSomeIP and DDS; no physical car")
    write(out / "qualification-plan.json", p)
    status = {"complete": False, "finished": []}
    write(out / "progress.json", status)

    def run(label, script, *args):
        dest = out / label
        cmd = [sys.executable, str(HERE / script), "--out", str(dest),
               "--bin-dir", str(bin_dir), "--domain", str(domain), *map(str, args)]
        print("starting", label, flush=True)
        with (out / (label + ".log")).open("x") as log:
            subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        status["finished"].append(label)
        write(out / "progress.json", status)

    run("exp1-freeze", "benchmark.py", "--scenario", "smoke", "--repeats", p["pairs"])
    run("exp5-depth", "benchmark.py", "--scenario", "pressure", "--axis", "slow-depth",
        "--rate", 1000, "--count", 3000, "--slow-ms", 25, "--repeats", p["pairs"])
    for label, experiment, policy, fault, matrix in CASES:
        run(label, "routed_run.py", "--experiment", experiment, "--policy", policy,
            "--fault", fault, "--matrix", matrix, "--duration", p["flap_seconds" if experiment == "flap" else "ha_seconds"])
    for rate in p["rates_hz"]:
        run(f"exp4-{rate}", "neighbor_benchmark.py", "--repeats", p["pairs"],
            "--telemetry-hz", rate, "--duration", p["neighbor_seconds"])
    run("metrics-ab", "metrics_benchmark.py", "--repeats", p["pairs"], "--duration", p["neighbor_seconds"],
        "--scrape-hz", p["scrape_hz"], "--margin-ms", p["metrics_margin_ms"])
    result = replay(out)
    write(out / "qualification-summary.json", result)
    status["complete"] = True
    write(out / "progress.json", status)
    return result


def replay(out):
    p = read(out / "qualification-plan.json")
    for k, v in plan(p["profile"]).items():
        check(p.get(k) == v, "changed predeclared plan: " + k)
    binaries = p["binaries"]

    def check_build(m):
        keys = m.get("binary_sha256", m.get("sha256", {}))
        check(all(keys.get(r) == binaries[r] for r in ROLES), "capture belongs to another build")

    result = {"schema": 1, "profile": p["profile"], "binaries": binaries, "baseline": {}, "ha": {}, "noisy": {}}
    for label, axis, scenario in (("exp1-freeze", "gateway", "smoke"), ("exp5-depth", "slow-depth", "pressure")):
        d = out / label
        rec = audit_batch.audit(d)
        check(rec["verified_pairs"] == p["pairs"] and rec["axis"] == axis and rec["scenario"] == scenario, "incorrect baseline treatment")
        result["baseline"][label] = rec
    for label, experiment, policy, fault, matrix in CASES:
        d = out / label
        m = read(d / "manifest.json")
        check((m["experiment"],m["policy"],m["fault"],m["matrix"]) == (experiment,policy,fault,matrix), "mislabeled HA arm: " + label)
        audit = routed_run.summarize(d)
        check(not audit["errors"], f"{label}: {audit['errors']}")
        result["ha"][label] = audit["metrics"]
    for rate in p["rates_hz"]:
        d = out / f"exp4-{rate}"
        for path in d.glob("pair-*/*/manifest.json"):
            m = read(path)
            check(m["telemetry_hz"] == rate and m["duration_s"] == p["neighbor_seconds"], "different neighbor workload")
        result["noisy"][str(rate)] = neighbor_benchmark.summarize_batch(d, p["pairs"])
    result["exporter"] = metrics_benchmark.compare(out / "metrics-ab", p["pairs"], p["metrics_margin_ms"])
    for mfile in out.rglob("manifest.json"):
        check_build(read(mfile))
    result["integrity_passed"] = True
    result["performance_margin_met"] = result["exporter"]["observed_within_margin"]
    result["scope"] = ("An observed effect is not a universal speedup. Forwarded means a successful gateway write, "
                       "not subscriber use. The frozen-slot interleaving has standalone real transport and deterministic tests.")
    return result


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--out", required=True, type=Path)
    a.add_argument("--bin-dir", type=Path, default=Path("build"))
    a.add_argument("--profile", choices=("quick","full"), default="full")
    a.add_argument("--domain", type=int, default=88)
    a.add_argument("--replay", action="store_true")
    a.add_argument("--require-margin",action="store_true",help="exit status 3 for unmet performance, independently of raw integrity")
    x = a.parse_args()
    if not 0 <= x.domain <= 100:
        a.error("ROS domain must be 0..100")
    result = replay(x.out.resolve()) if x.replay else collect(x.out.resolve(), x.bin_dir.resolve(), x.profile, x.domain)
    print(json.dumps({"integrity_passed": result["integrity_passed"], "performance_margin_met": result["performance_margin_met"],
                      "profile": result["profile"], "evidence": str(x.out)}))
    if x.require_margin and not result["performance_margin_met"]:raise SystemExit(3)


if __name__ == "__main__":
    main()
