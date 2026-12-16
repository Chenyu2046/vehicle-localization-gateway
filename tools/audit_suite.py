#!/usr/bin/env python3
"""Read-only audit of one complete deploy/verify.sh result, including the actual DDS observations."""
import argparse
import csv
import json
from pathlib import Path
import sys

if __package__:
    from . import audit_batch, benchmark, health_smoke, report
else:
    import audit_batch
    import benchmark
    import health_smoke
    import report


def check_health(folder):
    run = folder / 'run'
    summary = report.summarize(run, 200_000_000)
    errors = report.check(summary, 'smoke')
    if errors:
        raise ValueError(f'health run: {errors}')
    evidence = {(e.kind, e.epoch, e.sequence, e.captured_ns)
                for e in report.parse_file(run / 'gateway.csv')}
    order = []
    for line in (folder / 'health.log').read_text().splitlines():
        if not health_smoke.STATE.fullmatch(line.strip()):
            continue
        fields = line.split()
        if len(fields) == 1:
            order.append(fields[0])
            continue
        state, epoch, seq, timestamp = fields[0], *map(int, fields[2:5])
        kind = 'forward' if state == 'valid' else 'alert'
        if (kind, epoch, seq, timestamp) not in evidence:
            raise ValueError(f'unmatched health observation: {state} epoch={epoch} seq={seq}')
        order.append(f'{state}:{epoch}')
    expected = ['waiting', 'valid:1', 'stale:1', 'valid:2']
    if order not in (expected, expected + ['stale:2']):
        raise ValueError(f'unexpected health transitions: {order}')
    return order, summary['manifest']['sha256']


def check_late(folder):
    record = audit_batch.read(folder / 'observations.json')
    r, m = record['readers'], record['marks']
    values = {name: [sample['value'] for sample in items] for name, items in r.items()}
    if values != {'witness': ['waiting'], 'volatile': [], 'retained': ['waiting']}:
        raise ValueError('missing retained waiting state or unexpected volatile delivery')
    times = [m['witness_created_ns'], r['witness'][0]['at_ns'], m['volatile_created_ns'],
             m['two_readers_matched_ns'], m['retained_created_ns'], r['retained'][0]['at_ns'],
             m['observation_end_ns']]
    if times != sorted(times) or not all(isinstance(t, int) and t > 0 for t in times):
        raise ValueError('reader ordering does not prove a late join')
    with (folder / 'gateway.csv').open(newline='') as f:
        if list(csv.reader(f)) != [report.FIELDS]:
            raise ValueError('late join must have no provider data')
    lines = (folder / 'gateway.log').read_text().splitlines()
    if lines.index('VLG_GATEWAY_STARTED') >= lines.index('VLG_DDS_MATCHED'):
        raise ValueError('reader match did not follow gateway startup')
    return values


def audit(root):
    limits = audit_batch.read(root / 'runtime-limits.json')
    if (limits.get('verified_profile') is not True or limits.get('cgroup_version') not in (1, 2)
            or limits.get('cpu_quota') != 2 or limits.get('memory_limit_bytes') != 4 * 1024**3):
        raise ValueError('missing 2 CPU / 4 GiB runtime preflight')
    transitions, build = check_health(root / 'health')
    late = check_late(root / 'health-late')
    batches = {}
    for name, workload, axis, restart, hz, count, slow in (
        ('smoke', 'smoke', 'gateway', 'clean', 50, None, 25),
        ('kill', 'smoke', 'gateway', 'kill', 50, None, 25),
        ('pressure', 'pressure', 'gateway', None, 1000, 3000, 25),
        ('consumer', 'pressure', 'consumer', None, 50, 80, 225),
        ('slow-depth', 'pressure', 'slow-depth', None, 1000, 3000, 25),
    ):
        folder = root / name
        result = audit_batch.audit(folder)
        if (result['scenario'], result['axis'], result['restart_mode']) != (workload, axis, restart):
            raise ValueError(f'wrong workload or treatment: {name}')
        baseline, _ = benchmark.arm_order(0, axis)
        m = audit_batch.read(folder / 'pair-1' / baseline / 'manifest.json')
        if (m['requested_hz'], m['pressure_count'], m['slow_ms'], m['deadline_ms'],
                m['slow_depth'], m['sha256']) != (hz, count, slow, 200, 16, build):
            raise ValueError(f'{name}: wrong rate, timing, depth or binaries')
        batches[name] = result
    if len({b['verified_pairs'] for b in batches.values()}) != 1:
        raise ValueError('inconsistent number of pairs across batches')
    return {'runtime_preflight': limits, 'health': transitions, 'late_join': late, 'batches': batches}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.directory), indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, IndexError, ValueError, csv.Error) as exc:
        sys.exit(f'suite audit failed: {exc}')
