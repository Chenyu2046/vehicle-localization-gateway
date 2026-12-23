"""Verify actual A/B execution and common inputs without trusting folder names."""
import json
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text())


def exact_pairs(root, expected):
    names = {p.name for p in root.glob("pair-*") if p.is_dir()}
    if names != {f"pair-{i}" for i in range(1, expected + 1)}:
        raise ValueError("unexpected or missing pair directory")


def recorded_order(arms, previous_end=0):
    """Monotonic times are comparable only within this same-host batch."""
    for arm in arms:
        start, stop = arm["observation_start_ns"], arm["observation_end_ns"]
        if not isinstance(start, int) or not isinstance(stop, int) or not previous_end < start < stop:
            raise ValueError("arm order or observation window does not match the declared schedule")
        previous_end = stop
    return previous_end


def shared_inputs(pair, names, scheduler_treatment=False):
    """Routes and SOME/IP endpoints must be equal save for the factor under test."""
    snapshots = []
    for name in names:
        route = read(pair / name / "routes.json")
        if scheduler_treatment and route["scheduler"].pop("mode") != name:
            raise ValueError("scheduler arm mislabeled")
        snapshots.append((route, read(pair / name / "someip.json")))
    if snapshots[0] != snapshots[1]:
        raise ValueError("route or transport configuration changed between paired arms")
