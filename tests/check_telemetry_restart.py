#!/usr/bin/env python3
"""Kill a real synthetic UDP producer, not the gateway or another host process."""
import argparse
import json
from pathlib import Path
import queue
import signal
import socket
from statistics import median
import subprocess
import sys
import threading
import time


def producer(port, name, epoch, freeze):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as output:
        output.connect(("127.0.0.1", port))
        sequence, captured = 0, time.monotonic_ns()
        while True:
            output.send(f"VTL1 {name} {epoch} {sequence} {captured} 0".encode("ascii"))
            time.sleep(0.02)
            if not freeze:
                sequence += 1
                captured = time.monotonic_ns()


def run(binary):
    gateway = subprocess.Popen([binary, "0", "odom_speed:500", "oven_temp:2000"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    children = []
    rows, inbox = [], queue.Queue()

    def receive():
        try:
            for line in gateway.stdout:
                inbox.put(json.loads(line))
        except (OSError, ValueError) as exc:
            inbox.put(exc)

    reader = threading.Thread(target=receive, daemon=True)
    reader.start()

    def find(condition, begin=0):
        for row in rows[begin:]:
            if condition(row):
                return row
        end = time.monotonic() + 4
        while time.monotonic() < end:
            try:
                row = inbox.get(timeout=max(0, end - time.monotonic()))
            except queue.Empty:
                break
            if isinstance(row, Exception):
                raise row
            rows.append(row)
            if condition(row):
                return row
        raise AssertionError(f"timeout; saw {rows[-8:]}")

    def launch(name, epoch, mode):
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--producer",
                              str(port), name, str(epoch), mode],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append(p)
        return p

    try:
        port = find(lambda row: row["type"] == "ready")["port"]
        temperature = launch("oven_temp", 1, "advance")
        old = launch("odom_speed", 1, "freeze")
        first = find(lambda r: r["type"] == "sample" and r["stream"] == "odom_speed")
        assert (first["epoch"], first["sequence"]) == (1, 0)
        stale = find(lambda r: r.get("state") == "stale" and r["stream"] == "odom_speed")
        # Stale while the original publisher is still alive and sending duplicates.
        assert old.poll() is None and temperature.poll() is None
        duplicates = sum(r.get("stream") == "odom_speed" and r.get("reason") == "duplicate" for r in rows)
        assert duplicates >= 5
        old.kill()
        assert old.wait(timeout=2) == -signal.SIGKILL
        launch_ns = time.monotonic_ns()
        new = launch("odom_speed", 2, "advance")
        recovered = find(lambda r: r["type"] == "sample" and r["stream"] == "odom_speed" and r["epoch"] == 2)
        assert recovered["sequence"] == 0 and new.poll() is None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as output:
            output.sendto(f"VTL1 odom_speed 1 999 {first['captured_ns']} 0".encode(), ("127.0.0.1", port))
        find(lambda r: r.get("reason") == "older_epoch" and r.get("sequence") == 999)
        oven_samples = sum(r.get("stream") == "oven_temp" and r["type"] == "sample" for r in rows)
        assert oven_samples >= 5
        assert [r["state"] for r in rows if r["type"] == "health" and r["stream"] == "oven_temp"] == [
            "waiting", "valid"
        ]
        assert [r["state"] for r in rows if r["type"] == "health" and r["stream"] == "odom_speed"] == [
            "waiting", "valid", "stale", "valid"
        ]
        return {
            "new_process_launch_ns": launch_ns,
            "producer_sigkill_verified": True,
            "launch_new_process_to_gateway_accept_ms": (recovered["at_ns"] - launch_ns) / 1e6,
            "new_producer_capture_to_gateway_accept_ms": (recovered["at_ns"] - recovered["captured_ns"]) / 1e6,
            "stale_alert_after_exact_deadline_ms": (stale["at_ns"] - first["captured_ns"] - 500_000_000) / 1e6,
            "old_duplicates_during_watch": duplicates,
            "oven_samples_during_watch": oven_samples,
            "raw": rows,
        }
    finally:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        if gateway.poll() is None:
            gateway.terminate()
        try:
            rc = gateway.wait(timeout=3)
        except subprocess.TimeoutExpired:
            gateway.kill()
            gateway.wait()
            raise
        reader.join(timeout=1)
        if rc:
            raise RuntimeError(f"gateway failed: {gateway.stderr.read()}")


def main():
    if len(sys.argv) == 6 and sys.argv[1] == "--producer":
        producer(int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5] == "freeze")
        return
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if not 1 <= args.repeats <= 30:
        p.error("repeats must be 1..30")
    results = [run(args.binary) for _ in range(args.repeats)]
    metric = "launch_new_process_to_gateway_accept_ms"
    values = [entry[metric] for entry in results]
    assert min(values) >= 0
    summary = {"runs": len(values), "metric": metric, "median_ms": median(values),
               "min_ms": min(values), "max_ms": max(values)}
    if args.out:
        with args.out.open("x") as fh:
            json.dump({"summary": summary, "runs": results}, fh, indent=2)
            fh.write("\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
