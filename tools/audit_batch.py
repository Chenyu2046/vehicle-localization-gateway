#!/usr/bin/env python3
"""Read-only audit: reconstruct paired reports, medians and real denominators from CSV."""
import argparse
import collections
import copy
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys

if __package__:
    from . import benchmark, report
else:
    import benchmark
    import report


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'expected a regular evidence file: {path.name}')
    return json.loads(path.read_text(encoding='utf-8'))


def historical_report(current, schema):
    """Discard only fields not yet present in the release being checked."""
    result = copy.deepcopy(current)
    result['schema'] = schema
    if schema == 2:
        for run in result['runs'].values():
            run['freeze'].pop('replays_received_after_alert')
            for key in ('mode', 'phase1_exit_cause', 'phase1_exit_code', 'signal_to_fast_ms',
                        'exit_observed_to_spawn_ms', 'exit_observed_to_fast_ms'):
                run['restart'].pop(key)
    return result


def aggregate(runs, scenario, schema):
    computed = benchmark.metrics(runs, scenario)
    if schema < 4:
        for role in ('fast', 'slow'):
            computed.pop(f'use.{role}.accepted_age_us.p95')
    if schema == 2 and scenario == 'smoke':
        for field in ('freeze.replays_received_after_alert', 'restart.signal_to_fast_ms',
                      'restart.exit_observed_to_spawn_ms', 'restart.exit_observed_to_fast_ms'):
            computed.pop(field)
    return computed


def total_counts(runs):
    counts = collections.Counter()
    for one in runs:
        for section in ('counts', 'gateway'):
            for key, value in one[section].items():
                counts[f'{section}.{key}'] += value
        for reader, use in one['use'].items():
            for key in ('n', 'accepted', 'expired', 'past_deadline', 'accepted_past_deadline'):
                counts[f'use.{reader}.{key}'] += use[key]
    return dict(sorted(counts.items()))


def pressure_windows(folder, deadline_ns):
    """Separate decisions before the final emission from post-send queue drain."""
    last_send = max(e.at_ns for e in report.parse_file(folder / 'provider.csv'))
    result = {}
    for reader in ('fast', 'slow'):
        decisions = [e for e in report.parse_file(folder / f'{reader}.csv')
                     if e.kind == f'{reader}_use']
        for window, active in (('during_send', True), ('after_last_send', False)):
            rows = [e for e in decisions if (e.at_ns <= last_send) == active]
            accepted = [e.at_ns - e.captured_ns for e in rows if e.decision == 'accepted']
            result[f'{reader}.{window}'] = {
                'n': len(rows), 'accepted': len(accepted),
                'expired': sum(e.decision == 'expired' for e in rows),
                'accepted_past_deadline': sum(age >= deadline_ns for age in accepted),
                'accepted_age_us': report.distribution(age / 1000 for age in accepted),
            }
    return result


def aggregate_windows(windows):
    result = {}
    for key in windows[0]:
        records = [w[key] for w in windows]
        metrics = {name: sum(r[name] for r in records)
                   for name in ('n', 'accepted', 'expired', 'accepted_past_deadline')}
        distributions = [r['accepted_age_us'] for r in records if r['accepted']]
        metrics['runs_with_accepts'] = len(distributions)
        for q in ('p95', 'p99'):
            metrics[f'accepted_age_us_{q}_median'] = (statistics.median(d[q] for d in distributions)
                                                       if distributions else None)
        result[key] = metrics
    return result


def evidence_hash(root, files):
    digest = hashlib.sha256()
    for path in sorted(files):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'missing or linked evidence file: {path.name}')
        raw = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(65536), b''):
                raw.update(chunk)
        digest.update(path.relative_to(root).as_posix().encode() + b'\0' + raw.digest())
    return digest.hexdigest()


def audit(root):
    summary_path = root / 'summary.json'
    summary = read(summary_path)
    schema = summary['schema']
    workload, axis, n = summary['scenario'], summary['axis'], summary['requested_pairs']
    if schema not in (2, 3, 4) or workload not in ('smoke', 'pressure'):
        raise ValueError('unsupported evidence schema or workload')
    if (not summary['complete'] or summary['errors'] or not 1 <= n <= 100 or
            len(summary['pairs']) != n or len(list(root.glob('pair-*'))) != n):
        raise ValueError('incomplete, failed, missing or extra pair')
    restart = summary.get('restart_mode') if workload == 'smoke' else None
    if schema >= 3 and workload == 'smoke' and restart not in ('clean', 'kill'):
        raise ValueError('restart mode absent from summary')
    baseline, candidate = benchmark.arm_order(0, axis)
    by_arm = {'baseline': [], 'candidate': []}
    windows = {'baseline': [], 'candidate': []}
    settings = set()
    files = [summary_path]
    for index, entry in enumerate(summary['pairs']):
        pair = root / f'pair-{index + 1}'
        order = list(benchmark.arm_order(index, axis))
        if (pair.is_symlink() or entry['directory'] != pair.name or
                entry['order'] != order or not entry['passed']):
            raise ValueError(f'{pair.name}: unexpected order, directory or status')
        for name in order:
            folder = pair / name
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f'{pair.name}: missing or linked arm')
            required = ['provider.csv', 'gateway.csv', 'fast.csv', 'slow.csv', 'manifest.json',
                        'processes.csv', 'resources.csv']
            if workload == 'smoke':
                required.append('provider_restart.csv')
            if schema >= 4:
                required += ['fast.log', 'slow.log']
            for rel in required:
                file = folder / rel
                if file.is_symlink() or not file.is_file():
                    raise ValueError(f'{pair.name}/{name}: missing or linked {rel}')
                files.append(file)
        original = read(pair / 'report.json')
        files.append(pair / 'report.json')
        deadline = read(pair / candidate / 'manifest.json')['deadline_ms']
        rebuilt = report.compare(pair / candidate, pair / baseline, deadline * 1_000_000,
                                 workload, axis, restart)
        if rebuilt['errors'] or historical_report(rebuilt, schema) != original:
            errors = '; '.join(rebuilt['errors']) or 'saved report does not match the raw traces'
            raise ValueError(f'{pair.name}: {errors}')
        for label, data in rebuilt['runs'].items():
            if data['trace_sha256'] != summary['trace_sha256']:
                raise ValueError(f'{pair.name}: logical input trace changed')
            manifest = data['manifest']
            folder = pair / (candidate if label == 'candidate' else baseline)
            if schema >= 4:
                for reader in ('fast', 'slow'):
                    lines = (folder / f'{reader}.log').read_bytes().splitlines()
                    expected = f"VLG_DDS_DEPTH={manifest['observed_depths'][reader]}".encode()
                    if [x for x in lines if x.startswith(b'VLG_DDS_DEPTH=')] != [expected]:
                        raise ValueError(f'{pair.name}: missing or conflicting DDS depth evidence')
            keys = ('requested_hz', 'slow_ms', 'pressure_count', 'deadline_ms', 'scenario',
                    'sha256', 'domain_id', 'rmw_requested', 'extra_settle_s', 'restart_mode',
                    'expected_fix_readers', 'mode', 'use_guard', 'slow_depth')
            varied = {'gateway': 'mode', 'consumer': 'use_guard', 'slow-depth': 'slow_depth'}[axis]
            controls = {k: manifest.get(k) for k in keys if k != varied}
            settings.add(json.dumps(controls, sort_keys=True))
            by_arm[label].append(data)
            if workload == 'pressure':
                windows[label].append(pressure_windows(folder, deadline * 1_000_000))
    if len(settings) != 1:
        raise ValueError('workload parameters, binaries or configuration changed between pairs')
    computed = {label: aggregate(runs, workload, schema) for label, runs in by_arm.items()}
    if computed != summary['metrics']:
        raise ValueError('summary statistics do not match the raw evidence')
    result = {'verified_pairs': n, 'scenario': workload, 'axis': axis, 'restart_mode': restart,
              'evidence_sha256': evidence_hash(root, files), 'trace_sha256': summary['trace_sha256'],
              'totals': {label: total_counts(runs) for label, runs in by_arm.items()}}
    if workload == 'pressure':
        result['use_windows'] = {k: aggregate_windows(v) for k, v in windows.items()}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='one benchmark directory with summary.json')
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.directory), indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, IndexError, ValueError, csv.Error) as exc:
        sys.exit(f'audit failed: {exc}')
