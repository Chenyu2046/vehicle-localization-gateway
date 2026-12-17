#!/usr/bin/env python3
"""Paired bounded-queue experiment using a disposable, SIGSTOP'd local receiver."""
import argparse
import csv
import json
import os
from pathlib import Path
import signal
import socket
from statistics import median
import subprocess
import time

from bench_telemetry import quantiles_ns, ready, socket_drops

TTL_NS = 200_000_000


def await_stopped(proc):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        pid, status = os.waitpid(proc.pid, os.WUNTRACED | os.WNOHANG)
        if pid and os.WIFSTOPPED(status):
            return
        if pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            raise RuntimeError(f"gateway exited before pause: {proc.returncode}")
        time.sleep(0.001)
    raise TimeoutError("could not confirm local receiver pause")


def run(binary, output, pause_ms, request_kib, count):
    output.mkdir(parents=True, exist_ok=False)
    raw = output / "events.jsonl"
    offered = {}
    env = {**os.environ, "VLG_TELEMETRY_RX_KIB": str(request_kib)}
    with raw.open("w") as trace, (output / "stderr.log").open("w") as err:
        gateway = subprocess.Popen([binary, "0", "robot_speed:200"], stdout=trace, stderr=err, env=env)
        stopped = False
        try:
            port = ready(raw, gateway)
            with raw.open() as lines:
                buffer_bytes = json.loads(lines.readline())["udp_rx_buffer_bytes"]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
                tx.connect(("127.0.0.1", port))
                gateway.send_signal(signal.SIGSTOP)
                stopped = True
                await_stopped(gateway)
                start = time.monotonic_ns()
                for seq in range(count):
                    due = start + seq * pause_ms * 1_000_000 // count
                    if (rest := due - time.monotonic_ns()) > 0:
                        time.sleep(rest / 1e9)
                    captured = time.monotonic_ns()
                    tx.send(f"VTL1 robot_speed 1 {seq} {captured} 0".encode("ascii"))
                    offered[seq] = captured
                resume_at = time.monotonic_ns()
                gateway.send_signal(signal.SIGCONT)
                stopped = False
            time.sleep(0.35)
            drops = socket_drops(gateway.pid, port)
        finally:
            if stopped and gateway.poll() is None:
                gateway.send_signal(signal.SIGCONT)
            if gateway.poll() is None:
                gateway.terminate()
            try:
                if gateway.wait(timeout=4) != 0:
                    raise RuntimeError(f"gateway exit {gateway.returncode}")
            except subprocess.TimeoutExpired:
                gateway.kill()
                gateway.wait()
                raise

    with (output / "input.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["sequence", "captured_ns"])
        writer.writerows(offered.items())
    outcomes, ages = {}, []
    for line in raw.read_text().splitlines():
        row = json.loads(line)
        if row["type"] not in ("reject", "sample"):
            continue
        seq = row["sequence"]
        if seq in outcomes or seq not in offered or row.get("epoch") != 1 or row.get("stream") != "robot_speed":
            raise RuntimeError(f"unexpected identity {row}")
        age = row["at_ns"] - offered[seq]
        if row["type"] == "sample":
            if not (0 <= age < TTL_NS) or row["captured_ns"] != offered[seq]:
                raise RuntimeError(f"accepted stale or altered input {row}")
            outcomes[seq] = "accepted"
            ages.append(age)
        else:
            if row["reason"] != "expired" or age < TTL_NS:
                raise RuntimeError(f"unexpected policy result {row}")
            outcomes[seq] = "expired"
    missing = count - len(outcomes)
    result = {
        "requested_pause_ms": pause_ms, "observed_pause_ms": (resume_at - start) / 1e6,
        "requested_socket_kib": request_kib, "effective_socket_bytes": buffer_bytes,
        "offered": count, "accepted": len(ages), "expired": len(outcomes) - len(ages),
        "unobserved": missing, "linux_udp_socket_drops": drops, "accepted_age_us": quantiles_ns(ages),
    }
    (output / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--repeats", default=5, type=int)
    p.add_argument("--request-kib", default=512, type=int)
    args = p.parse_args()
    if not 1 <= args.repeats <= 20 or not 64 <= args.request_kib <= 1024:
        p.error("out of range")
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    for pause_ms in (40, 250):
        for trial in range(1, args.repeats + 1):
            order = (0, args.request_kib) if trial % 2 else (args.request_kib, 0)
            for request in order:
                data = run(str(args.binary.resolve()), args.out / f"{pause_ms}-{trial}-{request}",
                           pause_ms, request, 600)
                row = {"trial": trial, **data}
                results.append(row)
                print(json.dumps(row), flush=True)
    summary = []
    for pause_ms in (40, 250):
        for request in (0, args.request_kib):
            rows = [row for row in results if row["requested_socket_kib"] == request
                    and row["requested_pause_ms"] == pause_ms]
            summary.append({"pause_ms": pause_ms, "request_kib": request, **{
                field: median(r[field] for r in rows if r[field] is not None)
                if any(r[field] is not None for r in rows) else None
                for field in ("effective_socket_bytes", "accepted", "expired", "unobserved", "linux_udp_socket_drops")
            }})
    (args.out / "summary.json").write_text(json.dumps({"runs": results, "medians": summary}, indent=2)+"\n")


if __name__ == "__main__":
    main()
