#!/usr/bin/env python3
"""Observe live DDS health changes during the real two-provider fixture."""
import argparse
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
STATE = re.compile(r"^(waiting|unverified|(?:valid|stale) VLG1 \d+ \d+ \d+ .+)$")


def run(output: Path, domain: int, bin_dir: Path):
    output.mkdir(parents=True, exist_ok=False)
    environment = dict(os.environ)
    environment.update(
        ROS_DOMAIN_ID=str(domain),
        RMW_IMPLEMENTATION="rmw_fastrtps_cpp",
        FASTRTPS_DEFAULT_PROFILES_FILE=str(ROOT / "deploy/fastdds-shm.xml"),
        PYTHONUNBUFFERED="1",
        VLG_EXPECT_HEALTH_READERS="1",
        ROS_LOG_DIR=str(output / "observer-ros"),
    )
    environment.pop("ROS_LOCALHOST_ONLY", None)
    observer = [
        "ros2", "topic", "echo", "/vlg/health", "std_msgs/msg/String",
        "--field", "data", "--qos-durability", "transient_local",
        "--qos-reliability", "reliable",
    ]
    with (output / "health.log").open("w", encoding="utf-8") as local, (output / "health-errors.log").open("w", encoding="utf-8") as errors:
        proc = subprocess.Popen(observer, stdout=local, stderr=errors, env=environment)
        try:
            subprocess.run([
                sys.executable, str(ROOT / "tools/run.py"), "--scenario", "smoke",
                "--mode", "gate", "--domain", str(domain), "--bin-dir", str(bin_dir),
                "--out", str(output / "run"),
            ], check=True, timeout=90, env=environment)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    values = [v.strip() for v in (output / "health.log").read_text().splitlines() if STATE.fullmatch(v.strip())]
    def stage(s):
        p = s.split()
        return (p[0], int(p[2])) if len(p) >= 3 else (s, None)
    observed = [stage(x) for x in values]
    expected = iter([("waiting", None), ("valid", 1), ("stale", 1), ("valid", 2)])
    current = next(expected, None)
    for value in observed:
        if value == current:
            current = next(expected, None)
    if current is not None:
        raise RuntimeError(f"Missing {current}; observed {observed!r}")
    print("PASS DDS health waiting → valid epoch 1 → stale epoch 1 → valid epoch 2")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--domain", type=int, default=80)
    p.add_argument("--bin-dir", type=Path, default=ROOT / "build")
    args = p.parse_args()
    if not 0 <= args.domain <= 101:
        p.error("domain must be 0..101")
    run(args.out.resolve(), args.domain, args.bin_dir.resolve())


if __name__ == "__main__":
    main()
