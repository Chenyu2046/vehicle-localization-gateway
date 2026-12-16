#!/usr/bin/env python3
"""Counterbalanced A/B experiments. A failed pair invalidates the entire batch."""
import argparse
import csv
import json
import signal
import statistics
import sys

if __package__:
    from . import report, run
else:
    import report
    import run


COMMON = (
    'gateway.input_gap', 'gateway.fresh_received', 'gateway.fresh_rejected',
    'gateway.stale_received', 'gateway.stale_accepted', 'gateway.slot_replacements',
    'gateway.expired_in_queue', 'gateway.accepted_not_published', 'gateway.forward_to_fast_gap',
    'gateway.forward_to_slow_gap', 'counts.forward', 'counts.fast', 'counts.slow',
    'manifest.lifetime.gateway.mean_cpu_pct_one_core', 'manifest.lifetime.gateway.peak_rss_mib',
)
SMOKE = (
    'freeze.alerts_in_window', 'freeze.last_capture_to_alert_ms', 'freeze.over_deadline_ms',
    'restart.first_send_to_fast_ms', 'restart.process_spawn_to_fast_ms',
    'scenarios.stationary.fast', 'scenarios.freeze.fast', 'scenarios.restart.fast', 'scenarios.late_old.fast',
)
PRESSURE = tuple(f'pressure.{kind}.{field}' for kind in ('send', 'receive', 'forward', 'fast', 'slow')
                 for field in ('n', 'events_per_s', 'age_us.p50', 'age_us.p95', 'age_us.p99', 'age_us.max'))


def metrics(runs, scenario):
    # Statistics are over per-run measurements, not over pooled event populations.
    result = {}
    for field in COMMON + (SMOKE if scenario == 'smoke' else PRESSURE):
        values = []
        for sample in runs:
            value = sample
            for name in field.split('.'):
                value = value[name]
            if value is not None:
                values.append(value)
        result[field] = {'n': len(values), 'min': min(values, default=None),
                         'median': statistics.median(values) if values else None,
                         'max': max(values, default=None)}
    return result


def arm_order(index):
    return ('passthrough', 'gate') if index % 2 == 0 else ('gate', 'passthrough')


def save(path, payload):
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def benchmark(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    summary = {'schema': 1, 'scenario': args.scenario, 'requested_pairs': args.repeats,
               'complete': False, 'pairs': [], 'errors': []}
    traces = set()
    configurations = set()
    arms = {'baseline': [], 'candidate': []}
    try:
        for index in range(args.repeats):
            pair = out / f'pair-{index + 1}'
            pair.mkdir()
            order = arm_order(index)
            summary['pairs'].append({'directory': pair.name, 'order': order, 'passed': False})
            save(out / 'summary.json', summary)
            for mode in order:
                print(f'{pair.name} {mode}: {args.scenario}', flush=True)
                run.run(argparse.Namespace(**{**vars(args), 'out': pair / mode, 'mode': mode}))
            checked = report.compare(pair / 'gate', pair / 'passthrough',
                                     args.deadline_ms * 1_000_000, args.scenario)
            save(pair / 'report.json', checked)
            if checked['errors']:
                raise ValueError('; '.join(checked['errors']))
            for label, record in checked['runs'].items():
                traces.add(record['trace_sha256'])
                configurations.add(json.dumps(record['manifest']['sha256'], sort_keys=True))
                arms[label].append(record)
            if len(traces) != 1 or len(configurations) != 1:
                raise ValueError('trace, binaries or configuration changed between repeats')
            summary['pairs'][-1]['passed'] = True
        summary['trace_sha256'] = next(iter(traces))
        summary['metrics'] = {name: metrics(runs, args.scenario) for name, runs in arms.items()}
        summary['complete'] = True
    except (OSError, KeyError, ValueError, csv.Error, RuntimeError, KeyboardInterrupt) as exc:
        summary['errors'].append(str(exc) or type(exc).__name__)
        raise
    finally:
        save(out / 'summary.json', summary)
    print(f"PASS: {args.repeats} paired {args.scenario} run(s); {out / 'summary.json'}", flush=True)
    return summary


def interrupted(signum, frame):
    raise KeyboardInterrupt(f'interrupted by signal {signum}')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    try:
        benchmark(run.parse_args(paired=True))
    except (OSError, KeyError, ValueError, csv.Error, RuntimeError, KeyboardInterrupt) as exc:
        sys.exit(str(exc) or type(exc).__name__)
