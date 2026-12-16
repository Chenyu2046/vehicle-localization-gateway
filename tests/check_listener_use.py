#!/usr/bin/env python3
"""Exercise the actual ROS receiver with a trusted, isolated fixture publisher."""
import argparse
import csv
import io
import os
import subprocess
from pathlib import Path

DEADLINE_MS = 350
DEADLINE_NS = DEADLINE_MS * 1_000_000
POSITIONS = [(1, 0), (1, 0), (1, 2), (1, 1), (2, 0), (1, 3), (2, 1)]
FAST_ON = ["accepted", "duplicate", "accepted", "out_of_order",
           "accepted", "older_epoch", "invalid"]
SLOW_ON = ["expired"] * 6 + ["invalid"]


def require(truth, why):
    if not truth:
        raise ValueError(why)


def finish(process):
    if process.poll() is None:
        process.terminate()
    try:
        out, err = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        out, err = process.communicate()
    require(process.returncode == 0, f"listener exit {process.returncode}: {err}")
    return out


def analyze(out, role, guard):
    rows = [row for row in csv.DictReader(io.StringIO(out), strict=True) if row["epoch"] != "0"]
    # Scheduling can differ between roles and between runs, but each listener
    # executes callbacks serially. Preserve the raw receipt and use separately.
    require(len(rows) == 2 * len(POSITIONS), f"{role}: expected pairs; got {rows}")
    expected = (FAST_ON if role == "fast" else SLOW_ON) if guard else ["accepted"] * len(POSITIONS)
    for raw, use, position, decision in zip(rows[::2], rows[1::2], POSITIONS, expected):
        require(raw["kind"] == role and raw["decision"] == "delivered", f"{role}: {raw}")
        require(use["kind"] == role + "_use" and use["decision"] == decision,
                f"{role}: expected {decision}, got {use}")
        require((int(raw["epoch"]), int(raw["sequence"])) == position, f"{role}: wrong fixture order")
        require(all(raw[key] == use[key] for key in ("epoch", "sequence", "captured_ns", "scenario")),
                f"{role}: the use record changed source identity")
        t_raw, t_use, t_capture = map(int, (raw["at_ns"], use["at_ns"], raw["captured_ns"]))
        require(t_raw <= t_use, f"{role}: use precedes raw receipt")
        if guard and decision == "accepted":
            require(0 <= t_use - t_capture < DEADLINE_NS, f"{role}: accepted out-of-budget use")
    first_raw, first_use = rows[:2]
    receipt_age = int(first_raw["at_ns"]) - int(first_raw["captured_ns"])
    use_age = int(first_use["at_ns"]) - int(first_use["captured_ns"])
    require(0 <= receipt_age < DEADLINE_NS, f"{role}: fixture first sample was already stale at receipt")
    if role == "slow":
        require(use_age >= DEADLINE_NS, f"{role}: fixture did not cross deadline after receipt")
    print(f"{'on' if guard else 'off'} {role}: pairs={len(POSITIONS)} "
          f"first_receipt_ms={receipt_age / 1e6:.3f} first_use_ms={use_age / 1e6:.3f} "
          f"first_decision={first_use['decision']}")


def run(args, env, guard):
    procs = {}
    traces = {}
    try:
        for role in ("fast", "slow"):
            e = dict(env, VLG_LISTENER=role, VLG_SLOW_MS="0" if role == "fast" else "600")
            procs[role] = subprocess.Popen([args.listener], env=e, text=True,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run([args.probe], env=env, check=True, timeout=15)
    finally:
        # Terminate both before waiting; still reap each if one listener fails.
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
        failures = []
        for role, p in procs.items():
            try:
                traces[role] = finish(p)
            except ValueError as e:
                failures.append(str(e))
        require(not failures, "; ".join(failures))
    for role, trace in traces.items():
        if args.evidence:
            args.evidence.mkdir(parents=True, exist_ok=True)
            (args.evidence / f"{'on' if guard else 'off'}-{role}.csv").write_text(trace, encoding="utf-8")
        analyze(trace, role, guard)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("listener")
    parser.add_argument("probe")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    env = dict(os.environ, VLG_DEADLINE_MS=str(DEADLINE_MS))
    require(env.get("ROS_DOMAIN_ID"), "set ROS_DOMAIN_ID to an unused local domain")
    env.pop("VLG_USE_GUARD", None)  # Verify guarded mode is the default.
    bad = subprocess.run([args.listener], env=dict(env, VLG_USE_GUARD="invalid"), text=True,
                         capture_output=True, timeout=3)
    require(bad.returncode == 1 and "invalid VLG_USE_GUARD" in bad.stderr,
            "unknown guard mode did not fail closed")
    run(args, env, True)
    run(args, dict(env, VLG_USE_GUARD="off"), False)
