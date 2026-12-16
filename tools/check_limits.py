#!/usr/bin/env python3
"""Verify our test container's runtime limits instead of trusting CLI flags."""
import argparse
import json
from pathlib import Path

GROUP = Path("/sys/fs/cgroup")


def limits(group):
    unified = group / "cpu.max"
    if unified.is_file():
        quota, period = unified.read_text().split()
        return {
            "cgroup_version": 2,
            "cpu_quota": None if quota == "max" else int(quota) / int(period),
            "memory_limit_bytes": bound((group / "memory.max").read_text().strip()),
        }
    for controller in ("cpu", "cpu,cpuacct"):
        cpu = group / controller
        if (cpu / "cpu.cfs_quota_us").is_file():
            quota = int((cpu / "cpu.cfs_quota_us").read_text())
            return {
                "cgroup_version": 1,
                "cpu_quota": None if quota < 0 else quota / int((cpu / "cpu.cfs_period_us").read_text()),
                "memory_limit_bytes": bound((group / "memory/memory.limit_in_bytes").read_text().strip()),
            }
    raise RuntimeError("No readable CPU and memory controller for this container")


def bound(value):
    return None if value == "max" else int(value)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    measured = limits(GROUP)
    measured["verified_profile"] = (
        measured["cpu_quota"] == 2
        and measured["memory_limit_bytes"] == 4 * 1024**3
    )
    args.out.write_text(json.dumps(measured, indent=2) + "\n", encoding="utf-8")
    if not measured["verified_profile"]:
        raise SystemExit("expected 2 CPU quota and 4 GiB memory limit")
    print("Verified 2 CPU quota and 4 GiB memory limit in cgroup")


if __name__ == "__main__":
    main()
