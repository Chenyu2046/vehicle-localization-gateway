#!/usr/bin/env python3
"""Timestamp JSONL as a separate pipe consumer; preserve the raw stream."""
import sys
import time

with open(sys.argv[1], "w", encoding="ascii") as clock:
    raw = sys.stdout.buffer
    for i, line in enumerate(sys.stdin.buffer):
        stamp = time.monotonic_ns()
        raw.write(line)
        clock.write(f"{stamp}\n")
        if i == 0:
            raw.flush()
