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
    'gateway.fresh_within_deadline', 'gateway.fresh_rejected_within_deadline',
    'gateway.stale_past_deadline', 'gateway.stale_accepted_past_deadline',
    'gateway.fast_past_deadline', 'gateway.slow_past_deadline',
    'gateway.expired_in_queue', 'gateway.accepted_not_published', 'gateway.forward_to_fast_gap',
    'gateway.forward_to_slow_gap', 'counts.forward', 'counts.fast', 'counts.slow',
    'manifest.lifetime.gateway.mean_cpu_pct_one_core', 'manifest.lifetime.gateway.peak_rss_mib',
) + tuple(f'use.{reader}.{field}' for reader in ('fast', 'slow')
          for field in ('n', 'accepted', 'expired', 'past_deadline', 'accepted_past_deadline',
                        'age_us.p95', 'age_us.p99', 'accepted_age_us.p95', 'accepted_age_us.p99'))
SMOKE = (
    'freeze.alerts_in_window', 'freeze.last_capture_to_alert_ms', 'freeze.over_deadline_ms',
    'freeze.replays_received_after_alert', 'restart.signal_to_fast_ms',
    'restart.exit_observed_to_spawn_ms', 'restart.exit_observed_to_fast_ms',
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


def arm_order(index, axis):
    arms = {'gateway': ('passthrough', 'gate'), 'consumer': ('guard-off', 'guard-on'),
            'slow-depth': ('depth-16', 'depth-1')}[axis]
    return arms if index % 2 == 0 else arms[::-1]


def save(path, payload):
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def benchmark(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    restart = args.restart if args.scenario == 'smoke' else None
    summary = {'schema': 4, 'scenario': args.scenario, 'axis': args.axis, 'requested_pairs': args.repeats,
               'restart_mode': restart or 'none',
               'complete': False, 'pairs': [], 'errors': []}
    traces = set()
    configurations = set()
    arms = {'baseline': [], 'candidate': []}
    try:
        for index in range(args.repeats):
            pair = out / f'pair-{index + 1}'
            pair.mkdir()
            order = arm_order(index, args.axis)
            summary['pairs'].append({'directory': pair.name, 'order': order, 'passed': False})
            save(out / 'summary.json', summary)
            for arm in order:
                print(f'{pair.name} {arm}: {args.scenario}', flush=True)
                mode = arm if args.axis == 'gateway' else 'gate'
                guard = arm.split('-')[1] if args.axis == 'consumer' else args.use_guard
                depth = int(arm.split('-')[1]) if args.axis == 'slow-depth' else args.slow_depth
                run.run(argparse.Namespace(**{**vars(args), 'out': pair / arm,
                                               'mode': mode, 'use_guard': guard, 'slow_depth': depth}))
            baseline, candidate = arm_order(0, args.axis)
            checked = report.compare(pair / candidate, pair / baseline,
                                     args.deadline_ms * 1_000_000, args.scenario, args.axis, restart)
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
    if "--axis" in sys.argv and sys.argv[sys.argv.index("--axis")+1:][:1]==["noisy-neighbor"]:
        from neighbor_benchmark import main
        main()
        sys.exit(0)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        benchmark(run.parse_args(paired=True))
    except (OSError, KeyError, ValueError, csv.Error, RuntimeError, KeyboardInterrupt) as exc:
        sys.exit(str(exc) or type(exc).__name__)
