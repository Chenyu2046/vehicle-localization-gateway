#!/usr/bin/env python3
"""Synthetic acceptance test through the installed-style binary's real UDP port."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import threading
import time


def run(binary):
    # Invalid profiles must fail before a socket is opened and print no ready JSON.
    for args in (["99999", "odom:90"], ["0", "OdOm:90"],
                 ["0", "odom:90", "odom:80"], ["0", "odom:0"],
                 ["0"] + [f"stream{i}:90" for i in range(33)]):
        denied = subprocess.run([binary, *args], capture_output=True, timeout=3, text=True)
        assert denied.returncode != 0 and not denied.stdout, (args, denied)

    invalid_buffer = subprocess.run([binary, "0", "odom:90"], capture_output=True, timeout=3, text=True,
                                    env={**os.environ, "VLG_TELEMETRY_RX_KIB": "63"})
    assert invalid_buffer.returncode != 0 and not invalid_buffer.stdout

    gateway = subprocess.Popen(
        [binary, "0", "odom_speed:500", "oven_temp:2500"],
        env={**os.environ, "VLG_TELEMETRY_RX_KIB": "0"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    rows = []
    inbox = queue.Queue()

    def reader():
        for line in gateway.stdout:
            try:
                inbox.put(json.loads(line))
            except Exception as exc:
                inbox.put(exc)
                return
        inbox.put(EOFError("gateway stdout closed"))

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    def wait_for(predicate, timeout=4):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                row = inbox.get(timeout=max(0, end - time.monotonic()))
            except queue.Empty:
                break
            if isinstance(row, Exception):
                raise row
            rows.append(row)
            if predicate(row):
                return row
        raise AssertionError(f"no matching output; got {rows[-8:]}")

    try:
        ready = wait_for(lambda row: row["type"] == "ready")
        assert ready["bind"] == "127.0.0.1" and 0 < ready["port"] <= 65535 and ready["udp_rx_buffer_bytes"] > 0
        wait_for(lambda row: row.get("state") == "waiting" and row.get("stream") == "oven_temp")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as producer:
            producer.connect(("127.0.0.1", ready["port"]))

            def send(stream, epoch, sequence, value, capture=None):
                if capture is None:
                    capture = time.monotonic_ns()
                raw = f"VTL1 {stream} {epoch} {sequence} {capture} {value}".encode()
                producer.send(raw)
                return raw

            def expect(kind, stream, seq=None, reason=None):
                return wait_for(lambda r: r["type"] == kind and r.get("stream") == stream
                                and (seq is None or r.get("sequence") == seq)
                                and (reason is None or r.get("reason") == reason))

            send("odom_speed", 1, 0, 0)
            expect("sample", "odom_speed", 0)
            frozen = send("odom_speed", 1, 1, 0)
            expect("sample", "odom_speed", 1)
            send("oven_temp", 1, 0, "87.5")
            expect("sample", "oven_temp", 0)
            for seq in (1, 2, 3):
                producer.send(frozen)
                expect("reject", "odom_speed", 1, "duplicate")
                send("oven_temp", 1, seq, "87.5")
                expect("sample", "oven_temp", seq)
                time.sleep(0.12)
            # The deadline expires autonomously: no packet is injected to elicit it.
            stale = wait_for(lambda r: r.get("state") == "stale" and r["stream"] == "odom_speed")
            assert stale["at_ns"] - int(frozen.split()[4]) >= 500_000_000
            assert not any(r.get("stream") == "oven_temp" and r.get("state") == "stale" for r in rows)
            producer.send(frozen)
            expect("reject", "odom_speed", 1, "duplicate")
            send("odom_speed", 50, 0, 1, time.monotonic_ns() + 10_000_000_000)
            expect("reject", "odom_speed", 0, "invalid")
            send("odom_speed", 51, 0, 1, time.monotonic_ns() - 1_000_000_000)
            expect("reject", "odom_speed", 0, "out_of_order")
            time.sleep(0.005)  # leave margin past the known boundary after stale
            send("odom_speed", 52, 0, 1, int(frozen.split()[4]) + 1)
            expect("reject", "odom_speed", 0, "expired")
            send("odom_speed", 2, 0, 0)
            recovered = expect("sample", "odom_speed", 0)
            assert recovered["epoch"] == 2
            wait_for(lambda r: r.get("stream") == "odom_speed" and r.get("state") == "valid")
            send("odom_speed", 1, 42, 0)
            expect("reject", "odom_speed", 42, "older_epoch")
            send("not_configured", 1, 0, 0)
            expect("reject", "not_configured", 0, "unknown_stream")
            for bad in (b"VLG1 1 0 1 2 3 1", frozen + b" " * 300, b"", frozen + b"\x00"):
                producer.send(bad)
                expect("reject", None, reason="malformed")
            send("oven_temp", 1, 4, "87.5")
            expect("sample", "oven_temp", 4)

        expected = {("odom_speed", 1, 0), ("odom_speed", 1, 1), ("odom_speed", 2, 0)}
        expected |= {("oven_temp", 1, i) for i in range(5)}
        accepted = [(r["stream"], r["epoch"], r["sequence"]) for r in rows if r["type"] == "sample"]
        assert Counter(accepted) == Counter(expected), accepted
        assert [r["state"] for r in rows if r["type"] == "health" and r["stream"] == "odom_speed"] == [
            "waiting", "valid", "stale", "valid"
        ]
        assert [r["state"] for r in rows if r["type"] == "health" and r["stream"] == "oven_temp"] == [
            "waiting", "valid"
        ]
    finally:
        gateway.terminate()
        try:
            rc = gateway.wait(timeout=3)
        except subprocess.TimeoutExpired:
            gateway.kill()
            gateway.wait()
            raise
        thread.join(timeout=1)
    assert rc == 0, gateway.stderr.read()
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("binary")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    rows = run(args.binary)
    if args.out:
        args.out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    reasons = Counter(r["reason"] for r in rows if r["type"] == "reject")
    print(f"PASS: 8/8 expected samples; 0 unexpected samples; rejects={dict(reasons)}")
