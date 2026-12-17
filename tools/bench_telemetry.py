#!/usr/bin/env python3
"""Reproducible local VTL1 throughput and paired implementation measurements."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import signal
import socket
import sys
import subprocess
import time


def clamp_cpu(cpus, index):
    return cpus[min(index, len(cpus) - 1)]


def quantiles_ns(values):
    values = sorted(values)
    return {
        f"p{p}_us": values[max(0, math.ceil(len(values) * p / 100) - 1)] / 1000 if values else None
        for p in (50, 95, 99)
    }


def vm_kib(pid, field):
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith(f"{field}:"):
                return int(line.split()[1])
    except (FileNotFoundError, PermissionError):
        return None
    return None


def socket_drops(pid, port):
    """Read just the measured child's bound IPv4 loopback UDP endpoint."""
    local = f"0100007F:{port:04X}"
    try:
        with Path(f"/proc/{pid}/net/udp").open() as table:
            return next((int(cols[-1]) for cols in (line.split() for line in table)
                         if len(cols) >= 13 and cols[1] == local), None)
    except (OSError, ValueError):
        return None


def ready(file, process):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        with file.open() as fh:
            line = fh.readline()
        if line.strip().endswith("}"):
            row = json.loads(line)
            if row.get("type") == "ready" and row.get("bind") == "127.0.0.1":
                return row["port"]
            raise RuntimeError(f"unexpected startup: {row}")
        if process.poll() is not None:
            raise RuntimeError(f"gateway exited before ready: {process.returncode}")
        time.sleep(0.01)
    raise TimeoutError("gateway did not become ready")


def run(binary, directory, rate, seconds, streams, child_cpu, observer_cpu, probe_hz, rx_kib):
    directory.mkdir(parents=True, exist_ok=False)
    stream_names = [f"sensor{i:02d}" for i in range(streams)]
    events = directory / "events.jsonl"
    n = int(rate * seconds)
    def stream_for(i):
        if not probe_hz:
            return stream_names[i % streams]
        if i == 0 or i * probe_hz // rate != (i - 1) * probe_hz // rate:
            return stream_names[0]
        return stream_names[1 + (i - i * probe_hz // rate - 1) % (streams - 1)]

    captures = []
    observer = None
    arrivals = directory / "observer_ns.txt"
    with events.open("wb") as raw, (directory / "stderr.log").open("wb") as err:
        process = subprocess.Popen(
            ["taskset", "-c", str(child_cpu), str(binary), "0",
             *(name + ":200" for name in stream_names)],
            stdout=raw if observer_cpu is None else subprocess.PIPE, stderr=err,
            env={**os.environ, "VLG_TELEMETRY_RX_KIB": str(rx_kib)},
        )
        try:
            if observer_cpu is not None:
                observer = subprocess.Popen(["taskset", "-c", str(observer_cpu), sys.executable,
                    str(Path(__file__).with_name("observe_telemetry.py")), str(arrivals)],
                    stdin=process.stdout, stdout=raw, stderr=err)
                process.stdout.close()
            port = ready(events, process)
            with events.open() as fh:
                effective_rx_bytes = json.loads(fh.readline()).get("udp_rx_buffer_bytes")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
                tx.connect(("127.0.0.1", port))
                # Pace at 1 ms boundaries; identical index/stream/value for both arms.
                # A burst contains exactly the fixed-rate interval's due frames.
                start = time.monotonic_ns()
                for i in range(n):
                    if i == 0 or i * 1000 // rate != (i - 1) * 1000 // rate:
                        due = start + (i * 1000 // rate) * 1_000_000
                        wait_ns = due - time.monotonic_ns()
                        if wait_ns > 0:
                            time.sleep(wait_ns / 1e9)
                    stamp = time.monotonic_ns()
                    stream = stream_for(i)
                    tx.send(f"VTL1 {stream} 1 {i} {stamp} {i % 5}".encode())
                    captures.append(stamp)
                finish = time.monotonic_ns()
            time.sleep(0.25)
            peak_rss = vm_kib(process.pid, "VmHWM")
            socket_rx_drops = socket_drops(process.pid, port)
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                end = time.monotonic() + 3
                while True:
                    pid, status, resources = os.wait4(process.pid, os.WNOHANG)
                    if pid:
                        process.returncode = os.waitstatus_to_exitcode(status)
                        break
                    if time.monotonic() >= end:
                        process.kill()
                        process.wait()
                        raise TimeoutError("gateway did not exit")
                    time.sleep(0.01)
            else:
                raise RuntimeError(f"gateway exited early: {process.returncode}")
            if observer:
                if observer.wait(timeout=5) != 0:
                    raise RuntimeError(f"pipe observer failed: {observer.returncode}")
        if process.returncode != 0:
            raise RuntimeError(f"gateway failed: {process.returncode}")

    with (directory / "input.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["stream", "epoch", "sequence", "captured_ns", "value"])
        writer.writerows((stream_for(i), 1, i, time_ns, i % 5)
                         for i, time_ns in enumerate(captures))

    delivered, observed, policy_dropped = {}, {}, {}
    raw_rows = events.read_text().splitlines()
    observed_at = arrivals.read_text().splitlines() if observer else ()
    if observer and len(observed_at) != len(raw_rows):
        raise RuntimeError("pipe consumer trace length mismatch")
    for line_no, line in enumerate(raw_rows):
        row = json.loads(line)
        k = row["type"]
        if k not in ("sample", "reject"):
            if k not in ("health", "ready"):
                raise RuntimeError(f"unknown row format: {row}")
            continue
        i = row.get("sequence", -1)
        if not (0 <= i < n and row.get("epoch") == 1 and row.get("stream") == stream_for(i)):
            raise RuntimeError(f"unattributed event: {row}")
        if i in delivered or i in policy_dropped:
            raise RuntimeError(f"duplicate result: {row}")
        if k == "sample":
            assert row["captured_ns"] == captures[i] and row["value"] == i % 5, row
            age = row["at_ns"] - row["captured_ns"]
            assert 0 <= age < 200_000_000, row
            delivered[i] = age
            if observer:
                observed_age = int(observed_at[line_no]) - captures[i]
                if observed_age < age:
                    raise RuntimeError("observer clock precedes gateway time")
                observed[i] = observed_age
        else:
            policy_dropped[i] = row["reason"]
    unobserved = n - len(delivered) - len(policy_dropped)
    probe_expected = [i for i in range(n) if stream_for(i) == stream_names[0]]
    probe_delivered = [delivered[i] for i in probe_expected if i in delivered]
    probe_observed = [observed[i] for i in probe_expected if i in observed]
    effective_seconds = (finish - start) / 1e9
    cpu_seconds = resources.ru_utime + resources.ru_stime
    result = {
        "rate_target_per_s": rate, "streams": streams, "offered": n,
        "phase_seconds": effective_seconds, "phase_start_ns": start, "phase_finish_ns": finish,
        "offered_per_s": n / effective_seconds,
        "accepted": len(delivered), "policy_rejected": len(policy_dropped),
        "policy_reasons": {s: list(policy_dropped.values()).count(s) for s in sorted(set(policy_dropped.values()))},
        "unobserved": unobserved, "throughput_per_s": len(delivered) / effective_seconds,
        "gateway_age_us": quantiles_ns(delivered.values()),
        "pipe_observer_age_us": quantiles_ns(observed.values()) if observer else None,
        "first_stream": {"name": stream_names[0], "offered": len(probe_expected),
                         "accepted": len(probe_delivered), "gateway_age_us": quantiles_ns(probe_delivered),
                         "pipe_observer_age_us": quantiles_ns(probe_observed) if observer else None},
        "cpu_user_system_seconds_process_lifetime": cpu_seconds,
        "gateway_cpu_ms_per_1000_offered": cpu_seconds * 1_000_000 / n,
        "gateway_peak_rss_kib": peak_rss,
        "linux_udp_socket_drops": socket_rx_drops,
        "requested_socket_kib": rx_kib, "effective_socket_bytes": effective_rx_bytes,
    }
    (directory / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def describe_cpus():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.partition(":")[2].strip()
    except (OSError, PermissionError):
        pass
    return None


def digest(file):
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()


def median_summary(results):
    from statistics import median
    summary = {}
    for arm in sorted({r["arm"] for r in results}):
        summary[arm] = {}
        for rate in sorted({r["rate_target_per_s"] for r in results if r["arm"] == arm}):
            rows = [r for r in results if r["arm"] == arm and r["rate_target_per_s"] == rate]
            out = {}
            for key in ("throughput_per_s", "policy_rejected", "unobserved", "gateway_cpu_ms_per_1000_offered",
                        "gateway_peak_rss_kib", "linux_udp_socket_drops"):
                vals = [r[key] for r in rows if r[key] is not None]
                out[key] = {"median": median(vals), "min": min(vals), "max": max(vals)} if vals else None
            for key in ("p50_us", "p95_us", "p99_us"):
                vals = [r["gateway_age_us"][key] for r in rows if r["gateway_age_us"][key] is not None]
                out[key] = {"median": median(vals), "min": min(vals), "max": max(vals)} if vals else None
            for key in ("p50_us", "p95_us", "p99_us"):
                vals = [r["pipe_observer_age_us"][key] for r in rows
                        if r["pipe_observer_age_us"] and r["pipe_observer_age_us"][key] is not None]
                if vals:
                    out["observer_" + key] = {"median": median(vals), "min": min(vals), "max": max(vals)}
            summary[arm][rate] = out
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--baseline-rx-kib", type=int, default=0)
    p.add_argument("--candidate-rx-kib", type=int, default=0)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--rates", nargs="+", type=int, default=[1000, 5000, 15000])
    p.add_argument("--seconds", type=float, default=2.0)
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--streams", type=int, default=16)
    p.add_argument("--first-stream-hz", type=int, default=0,
                   help="reserve an evenly paced low-rate stream; 0 uses uniform round robin")
    p.add_argument("--pipe-observer", action="store_true",
                   help="measure complete lines at a separate consumer; requires 3 logical CPUs")
    args = p.parse_args()
    if not (1 <= args.streams <= 32 and 1 <= args.repeats <= 50 and 0.1 <= args.seconds <= 120
            and all(1 <= r <= 100_000 and int(r * args.seconds) >= 1 for r in args.rates)
            and len(args.rates) == len(set(args.rates))
            and 0 <= args.first_stream_hz
            and (args.first_stream_hz == 0 or (args.streams >= 2 and args.first_stream_hz < min(args.rates)))):
        p.error("invalid stream count, repetitions, rate or duration")
    if any(rx != 0 and not 64 <= rx <= 1024 for rx in (args.baseline_rx_kib, args.candidate_rx_kib)):
        p.error("receive-buffer request must be 0 or 64..1024 KiB")
    args.out.mkdir(parents=True, exist_ok=False)
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < (3 if args.pipe_observer else 2):
        p.error("requires 2 available logical CPUs (3 with --pipe-observer)")
    producer_cpu, child_cpu = clamp_cpu(cpus, 0), clamp_cpu(cpus, 1)
    observer_cpu = cpus[2] if args.pipe_observer else None
    os.sched_setaffinity(0, {producer_cpu})
    binaries = {"candidate": args.candidate.resolve()}
    if args.baseline:
        binaries["baseline"] = args.baseline.resolve()
    results = []
    provenance = {
        "target_duration_s": args.seconds, "repeats": args.repeats, "streams": args.streams,
        "first_stream_hz": args.first_stream_hz,
        "cpu_model_if_available": describe_cpus(), "machine": platform.machine(), "kernel": platform.release(),
        "producer_cpu": producer_cpu, "gateway_cpu": child_cpu, "observer_cpu": observer_cpu,
        "binary_sha256": {k: digest(v) for k, v in binaries.items()},
        "requested_socket_kib": {"baseline": args.baseline_rx_kib, "candidate": args.candidate_rx_kib},
        "latency": "capture at synthetic producer to policy decision at gateway for delivered frames; nearest rank",
        "lost": "unobserved = sent - accepted - recorded rejection; no attribution to transport vs gateway",
    }
    (args.out / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    for rate in args.rates:
        for trial in range(1, args.repeats + 1):
            order = ("baseline", "candidate") if trial % 2 else ("candidate", "baseline")
            for arm in order:
                if arm not in binaries:
                    continue
                result = run(binaries[arm], args.out / f"{rate}-{trial}-{arm}", rate, args.seconds,
                             args.streams, child_cpu, observer_cpu, args.first_stream_hz,
                             args.baseline_rx_kib if arm == "baseline" else args.candidate_rx_kib)
                row = {"arm": arm, "trial": trial, **result}
                results.append(row)
                print(json.dumps(row), flush=True)
    (args.out / "summary.json").write_text(json.dumps({"provenance": provenance, "runs": results,
        "by_arm_medians": median_summary(results)}, indent=2) + "\n")


if __name__ == "__main__":
    main()
