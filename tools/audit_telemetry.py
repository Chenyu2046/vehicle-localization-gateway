#!/usr/bin/env python3
"""Independent read-back of counts, identities and policy latency from raw traces."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from itertools import zip_longest
from pathlib import Path


def audit_run(directory, run):
    def get_int(row, key):
        return int(row[key])

    samples = {}
    digest = hashlib.sha256()
    with (directory / "input.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            key = (row["stream"], get_int(row, "epoch"), get_int(row, "sequence"))
            if key in samples:
                raise ValueError(f"duplicate input identity: {key}")
            samples[key] = (get_int(row, "captured_ns"), get_int(row, "value"))
            digest.update(f"{key[0]},{key[1]},{key[2]},{row['value']}\n".encode("ascii"))
    if len(samples) != run["offered"]:
        raise ValueError("offered count mismatch")
    seen = set()
    ages = []
    rejects = Counter()
    ready = 0
    pipe = directory / "observer_ns.txt"
    pipe_ages = []
    first_ages, first_pipe_ages = [], []
    first = run.get("first_stream", {}).get("name")
    pipe_timestamps = pipe.read_text().splitlines() if pipe.exists() else None
    with (directory / "events.jsonl").open() as stream:
        events = stream if pipe_timestamps is None else zip_longest(stream, pipe_timestamps)
        for entry in events:
            if pipe_timestamps is None:
                line, observed_at = entry, None
            else:
                line, observed_at = entry
                if line is None or observed_at is None:
                    raise ValueError("observed timestamp count differs from output rows")
            item = json.loads(line)
            kind = item["type"]
            if kind == "ready":
                ready += 1
                if item["bind"] != "127.0.0.1" or not 0 < item["port"] <= 65535:
                    raise ValueError("unexpected listener scope")
                continue
            if kind == "health":
                if item["state"] not in ("waiting", "valid", "stale"):
                    raise ValueError("unexpected health")
                continue
            if kind not in ("sample", "reject"):
                raise ValueError(f"unknown output {item}")
            key = (item["stream"], item["epoch"], item["sequence"])
            if key in seen or key not in samples:
                raise ValueError(f"duplicate or unexpected output identity: {key}")
            seen.add(key)
            capture, value = samples[key]
            age = item["at_ns"] - capture
            if kind == "sample":
                if (item["captured_ns"], item["value"]) != (capture, value):
                    raise ValueError(f"output differs from input: {key}")
                if not 0 <= age < 200_000_000:
                    raise ValueError(f"accepted invalid age: {key} {age}")
                ages.append(age)
                if key[0] == first:
                    first_ages.append(age)
                if observed_at is not None:
                    observer_age = int(observed_at) - capture
                    if observer_age < age:
                        raise ValueError(f"observer saw sample before gateway accepted: {key}")
                    pipe_ages.append(observer_age)
                    if key[0] == first:
                        first_pipe_ages.append(observer_age)
            else:
                rejects[item["reason"]] += 1
    if ready != 1:
        raise ValueError("missing or duplicated readiness event")
    def quantiles_of(data):
        data.sort()
        return {f"p{p}_us": data[(len(data) * p + 99) // 100 - 1] / 1000 if data else None
                for p in (50, 95, 99)}
    quantiles = quantiles_of(ages)
    if pipe_timestamps is not None and quantiles_of(pipe_ages) != run.get("pipe_observer_age_us"):
        raise ValueError("pipe-observer percentiles differ from raw output")
    if first:
        independently_counted = {"name": first, "offered": sum(k[0] == first for k in samples),
                                 "accepted": len(first_ages), "gateway_age_us": quantiles_of(first_ages),
                                 "pipe_observer_age_us": quantiles_of(first_pipe_ages) if pipe_timestamps is not None else None}
        if run["first_stream"] != independently_counted:
            raise ValueError("first stream metrics differ from raw events")
    if "phase_start_ns" in run:
        start, finish = run["phase_start_ns"], run["phase_finish_ns"]
        if not start <= min(c for c, _ in samples.values()) <= max(c for c, _ in samples.values()) <= finish:
            raise ValueError("capture clock outside measured phase window")
        seconds = (finish - start) / 1e9
        if (seconds, len(samples) / seconds, len(ages) / seconds) != (
                run["phase_seconds"], run["offered_per_s"], run["throughput_per_s"]):
            raise ValueError("reported rate differs from raw counts and phase duration")
    unobserved = len(samples) - len(seen)
    actual = (len(ages), rejects.total() if hasattr(rejects, "total") else sum(rejects.values()),
              unobserved, dict(rejects), quantiles)
    reported = (run["accepted"], run["policy_rejected"], run["unobserved"],
                run["policy_reasons"], run["gateway_age_us"])
    if actual != reported:
        raise ValueError(f"benchmark summary mismatch: reported {reported}, raw {actual}")
    return digest.hexdigest(), len(samples), len(ages), unobserved


def audit(directory, summary):
    pair_digests = {}
    seen_runs = set()
    totals = Counter()
    for report in summary["runs"]:
        rate, trial, arm = (report[key] for key in ("rate_target_per_s", "trial", "arm"))
        if arm not in ("candidate", "baseline") or not isinstance(rate, int) or not isinstance(trial, int):
            raise ValueError("invalid run key")
        key = (rate, trial, arm)
        if key in seen_runs:
            raise ValueError("run repeated in summary")
        seen_runs.add(key)
        run_dir = directory / f"{rate}-{trial}-{arm}"
        run_file = json.loads((run_dir / "report.json").read_text())
        if run_file != {k: v for k, v in report.items() if k not in ("arm", "trial")}:
            raise ValueError("per-run report differs from aggregate")
        digest, offered, accepted, missing = audit_run(run_dir, report)
        previous = pair_digests.setdefault((rate, trial), digest)
        if previous != digest:
            raise ValueError(f"paired trajectories differ for {rate}/{trial}")
        totals.update(runs=1, offered=offered, accepted=accepted, unobserved=missing)
    expected_runs = {p.name for p in directory.iterdir() if p.is_dir() and (p / "report.json").exists()}
    if not seen_runs or expected_runs != {"-".join(map(str, key)) for key in seen_runs}:
        raise ValueError("reported runs do not cover all pressure result directories")
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    a = parser.parse_args()
    summary = json.loads((a.directory / "summary.json").read_text())
    print(json.dumps({"status": "PASS", **audit(a.directory, summary)}, sort_keys=True))
