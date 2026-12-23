#!/usr/bin/env python3
"""Audit VLG single-host traces. Wall time and network timing are not interchangeable."""
import argparse
import collections
import csv
import hashlib
import json
import math
import signal
import sys
from pathlib import Path
from typing import NamedTuple

if __package__:
    from .routed_report import audit_routes
else:
    from routed_report import audit_routes

FIELDS = ['kind', 'at_ns', 'epoch', 'sequence', 'captured_ns', 'decision', 'scenario']
KINDS = ('send', 'receive', 'forward', 'replace', 'drop', 'alert', 'fast', 'slow', 'fast_use', 'slow_use')
TRUTH = {'stationary': 'fresh', 'freeze': 'stale', 'restart': 'fresh',
         'late_old': 'stale', 'pressure': 'fresh'}
DECISIONS = {'accepted', 'duplicate', 'older_epoch', 'out_of_order', 'expired', 'invalid'}


class Event(NamedTuple):
    kind: str
    at_ns: int
    epoch: int
    sequence: int
    captured_ns: int
    decision: str
    scenario: str

    def key(self):
        # Repeated frozen packets share a sample. Use multiplicities, not set membership.
        return self.scenario, self.epoch, self.sequence, self.captured_ns


def parse_file(path):
    with path.open(encoding='utf-8', newline='') as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows, None) != FIELDS:
            raise ValueError(f'{path.name}: expected {",".join(FIELDS)}')
        for line, r in enumerate(rows, 2):
            where = f'{path.name}:{line}'
            if len(r) != len(FIELDS) or r[0] not in KINDS or r[-1] not in TRUTH:
                raise ValueError(f'{where}: invalid row or unknown kind/scenario')
            e = Event(r[0], *(int(x) for x in r[1:5]), r[5], r[6])
            if any(x < 0 or x > 2**64 - 1 for x in e[1:5]) or e.captured_ns > e.at_ns:
                raise ValueError(f'{where}: bad timestamp or unsigned value')
            if e.kind == 'send' and TRUTH[e.scenario] != e.decision:
                raise ValueError(f'{where}: scenario conflicts with ground truth')
            if e.kind in ('receive', 'fast_use', 'slow_use') and e.decision not in DECISIONS:
                raise ValueError(f'{where}: unknown decision: {e.decision}')
            yield e


def load_trace(folder):
    events = {k: [] for k in KINDS}
    allowed = {'provider.csv': ('send',), 'provider_restart.csv': ('send',),
               'gateway.csv': ('receive', 'forward', 'replace', 'drop', 'alert'),
               'fast.csv': ('fast', 'fast_use'), 'slow.csv': ('slow', 'slow_use')}
    for path in sorted(folder.glob('*.csv')):
        if path.name not in ('resources.csv', 'processes.csv'):
            if path.name not in allowed and (folder / 'manifest.json').is_file():
                raise ValueError(f'{path.name}: unexpected event file in a process run')
            for e in parse_file(path):
                if e.kind not in allowed.get(path.name, KINDS):
                    raise ValueError(f'{path.name}: unexpected event kind {e.kind}')
                if path.name == 'provider_restart.csv' and e.scenario not in ('restart', 'late_old'):
                    raise ValueError('wrong workload in restarted provider')
                if path.name == 'provider.csv' and e.scenario in ('restart', 'late_old'):
                    raise ValueError('recovery must come from a new provider process')
                events[e.kind].append(e)
    for values in events.values():
        values.sort(key=lambda e: e.at_ns)
    if not events['send'] or not events['receive']:
        raise ValueError(f'{folder}: need nonempty send and receive traces')
    return events


def distribution(values):
    # Exact nearest rank; return null instead of inventing a zero for empty populations.
    v = sorted(values)
    return {'n': len(v), **{f'p{p}': v[math.ceil(len(v) * p / 100) - 1] if v else None
                            for p in (50, 95, 99)}, 'max': v[-1] if v else None}


def rate(rows):
    if len(rows) < 2:
        return None
    elapsed = rows[-1].at_ns - rows[0].at_ns
    return (len(rows) - 1) * 1e9 / elapsed if elapsed else None


def signature(sent):
    # Ignore absolute run clocks. Keep source order, ground truth, and capture identity
    # so re-stamping a frozen sample is distinguishable from replaying cached data.
    digest = hashlib.sha256()
    seen = {}
    for e in sent:
        capture_id = seen.setdefault(e.captured_ns, len(seen))
        digest.update(f'{e.scenario},{e.decision},{e.epoch},{e.sequence},{capture_id}\n'.encode())
    return digest.hexdigest()


def tally(rows):
    return collections.Counter(e.key() for e in rows)


def first_ns(rows, scenario):
    return next((e.at_ns for e in rows if e.scenario == scenario), None)


def interval_ms(end, start):
    return None if end is None or start is None else (end - start) / 1e6


def verify_source(sent):
    # Do not trust a stale/fresh label on its own. A freeze must reuse the last
    # stationary sample bit-for-bit as far as the logged identity is concerned.
    stationary = None
    prior_fresh = None
    restarted = False
    for e in sent:
        identity = (e.epoch, e.sequence, e.captured_ns)
        if e.scenario == 'freeze':
            if identity != stationary:
                raise ValueError('frozen sample was re-stamped or has no stationary reference')
        elif e.scenario == 'late_old':
            if identity != stationary or prior_fresh is None or e.epoch >= prior_fresh[0]:
                raise ValueError('late_old must replay a known sample from the previous epoch')
        else:
            if prior_fresh and (identity[:2] <= prior_fresh[:2] or identity[2] < prior_fresh[2]):
                raise ValueError('fresh trace has reused or regressed source metadata')
            if e.scenario == 'stationary':
                if restarted:
                    raise ValueError('stationary event after restart')
                stationary = identity
            if e.scenario == 'restart' and not restarted:
                if stationary is None or e.epoch <= stationary[0] or e.sequence != 0:
                    raise ValueError('restart must increase epoch and reset sequence')
                restarted = True
            prior_fresh = identity


def point_of_use(events, reader, deadline_ns, required):
    raw, used = events[reader], events[reader + '_use']
    if required or used:
        if len(raw) != len(used):
            raise ValueError(f'{reader}: missing or extra point-of-use observations')
        for delivered, item in zip(raw, used):
            if delivered.key() != item.key() or delivered.at_ns > item.at_ns:
                raise ValueError(f'{reader}: mismatched callback and use trace')
    decisions = collections.Counter(e.decision for e in used)
    ages = [e.at_ns - e.captured_ns for e in used]
    accepted = [e.at_ns - e.captured_ns for e in used if e.decision == 'accepted']
    return {'n': len(used), 'accepted': len(accepted), 'expired': decisions['expired'],
            'decisions': dict(sorted(decisions.items())),
            'past_deadline': sum(age >= deadline_ns for age in ages),
            'accepted_past_deadline': sum(age >= deadline_ns for age in accepted),
            'age_us': distribution(age / 1000 for age in ages),
            'accepted_age_us': distribution(age / 1000 for age in accepted)}


def restart_audit(manifest, launches, sent, first_recovery):
    """Use supervisor-observed times; the kernel exit instant is not directly known."""
    mode = manifest.get('restart_mode', 'unspecified')
    audit = {'mode': mode, 'phase1_exit_cause': None, 'phase1_exit_code': None,
             'signal_to_fast_ms': None, 'exit_observed_to_spawn_ms': None,
             'exit_observed_to_fast_ms': None}
    if mode == 'unspecified':  # Compatibility with traces from before fault-injection support.
        return audit
    if manifest['scenario'] == 'pressure':
        if mode != 'none':
            raise ValueError('pressure cannot contain an injected restart')
        return audit
    if mode not in ('clean', 'kill'):
        raise ValueError('smoke needs a recognized restart mode')
    phase1 = manifest.get('phase1', {})
    lifetime = manifest.get('lifetime', {})
    old = lifetime.get('provider', {})
    new = lifetime.get('provider_restart', {})
    if not old or not new or not {'provider', 'provider_restart'}.issubset(launches):
        raise ValueError('missing process evidence for provider restart')
    expected = -int(signal.SIGKILL) if mode == 'kill' else 0
    cause = 'controlled_sigkill' if mode == 'kill' else 'clean_exit'
    start, pid = launches['provider']
    spawn, _ = launches['provider_restart']
    if (pid != phase1.get('pid') or old.get('exit_code') != expected or
            old.get('expected_exit_code') != expected or phase1.get('exit_cause') != cause or
            new.get('exit_code') != 0):
        raise ValueError('provider exit does not match the planned restart')
    first = first_ns(sent, 'stationary')
    last = max((e.at_ns for e in sent if e.scenario == 'freeze'), default=None)
    exited = old.get('exit_observed_ns')
    times = [start, first, last]
    if mode == 'kill':
        if phase1.get('signal_sent') != 'SIGKILL':
            raise ValueError('missing controlled SIGKILL')
        times.extend([phase1.get('ready_at_ns'), phase1.get('signal_at_ns')])
        audit['signal_to_fast_ms'] = interval_ms(first_recovery, phase1.get('signal_at_ns'))
    elif any(phase1.get(k) is not None for k in ('signal_sent', 'signal_at_ns', 'ready_at_ns')):
        raise ValueError('clean restart must not include a kill signal')
    times.extend([exited, spawn, first_ns(sent, 'restart')])
    if not all(isinstance(t, int) and t >= 0 for t in times) or times != sorted(times):
        raise ValueError('provider restart timestamps missing or inconsistent')
    audit.update(phase1_exit_cause=cause, phase1_exit_code=expected,
                 exit_observed_to_spawn_ms=interval_ms(spawn, exited),
                 exit_observed_to_fast_ms=interval_ms(first_recovery, exited))
    return audit


def summarize(folder, deadline_ns):
    events = load_trace(folder)
    verify_source(events['send'])
    sent, received, forwarded = (events[k] for k in ('send', 'receive', 'forward'))
    accepted = [e for e in received if e.decision == 'accepted']
    sequenced = tally(accepted)
    consumed = tally(forwarded) + tally(events['replace']) + tally(events['drop'])
    if consumed - sequenced:
        raise ValueError(f'{folder}: more slot outcomes than accepted samples')
    # Don't accidentally credit drops in a transport layer to a sample policy.
    for child, parent, name in [(received, sent, 'receive vs send'),
                                (forwarded, accepted, 'forward vs accepted'),
                                (events['fast'], forwarded, 'fast vs forward'),
                                (events['slow'], forwarded, 'slow vs forward')]:
        if tally(child) - tally(parent):
            raise ValueError(f'{folder}: unmatched or excess observations: {name}')
    scenarios = {}
    for name, truth in TRUTH.items():
        counts = {k: sum(e.scenario == name for e in events[k])
                  for k in ('send', 'receive', 'forward', 'fast', 'slow')}
        if not counts['send']:
            continue
        counts['truth'] = truth
        counts['accepted'] = sum(e.scenario == name for e in accepted)
        scenarios[name] = counts
    stale = [e for e in received if TRUTH[e.scenario] == 'stale']
    fresh = [e for e in received if TRUTH[e.scenario] == 'fresh']
    # "Stale" here means replayed by the source; a repeated sample ID can
    # already be a replay long before it is 200 ms old.
    def past_deadline(e):
        return e.at_ns - e.captured_ns >= deadline_ns

    old = [e for e in stale if past_deadline(e)]
    on_time = [e for e in fresh if not past_deadline(e)]
    pressure = {}
    for kind in ('send', 'receive', 'forward', 'fast', 'slow'):
        series = [e for e in events[kind] if e.scenario == 'pressure']
        pressure[kind] = {'n': len(series), 'events_per_s': rate(series),
                          'age_us': distribution((e.at_ns - e.captured_ns) / 1e3 for e in series)}
    freeze = first_ns(sent, 'freeze')
    restart = first_ns(sent, 'restart')
    alerts = [e for e in events['alert'] if freeze is not None and e.at_ns >= freeze
              and (restart is None or e.at_ns < restart)]
    alarm = alerts[0] if alerts else None
    cached = next((e for e in sent if e.scenario == 'freeze'), None)
    if alarm and alarm[2:5] != cached[2:5]:
        raise ValueError('freeze alarm identifies a different sample')
    alarm_ns = alarm.at_ns if alarm else None
    launched = {}
    launches = folder / 'processes.csv'
    if launches.is_file():
        with launches.open(encoding='utf-8', newline='') as stream:
            for r in csv.DictReader(stream):
                if r['role'] in launched or int(r['pid']) <= 0:
                    raise ValueError('duplicate launch or invalid PID')
                launched[r['role']] = (int(r['at_ns']), int(r['pid']))
    boot_ns = launched.get('provider_restart', (None, None))[0]
    restart_fast = first_ns(events['fast'], 'restart')
    result = {
        'trace_sha256': signature(sent), 'deadline_ms': deadline_ns / 1e6,
        'counts': {k: len(v) for k, v in events.items()},
        'decisions': dict(sorted(collections.Counter(e.decision for e in received).items())),
        'scenarios': scenarios,
        'gateway': {'fresh_received': len(fresh), 'stale_received': len(stale),
                    'fresh_rejected': sum(e.decision != 'accepted' for e in fresh),
                    'stale_accepted': sum(e.decision == 'accepted' for e in stale),
                    'fresh_within_deadline': len(on_time),
                    'fresh_rejected_within_deadline': sum(e.decision != 'accepted' for e in on_time),
                    'stale_past_deadline': len(old),
                    'stale_accepted_past_deadline': sum(e.decision == 'accepted' for e in old),
                    'fast_past_deadline': sum(past_deadline(e) for e in events['fast']),
                    'slow_past_deadline': sum(past_deadline(e) for e in events['slow']),
                    'input_gap': len(sent) - len(received),
                    'accepted_not_published': len(accepted) - len(forwarded),
                    'slot_replacements': len(events['replace']),
                    'expired_in_queue': len(events['drop']),
                    'unaccounted_slot_outcomes': sum((sequenced - consumed).values()),
                    'forward_to_fast_gap': len(forwarded) - len(events['fast']),
                    'forward_to_slow_gap': len(forwarded) - len(events['slow'])},
        'freeze': {'alerts_in_window': len(alerts),
                   'replays_received_after_alert': sum(e.scenario == 'freeze' and e.at_ns > alarm_ns
                                                       for e in received) if alarm else None,
                   'first_replay_to_alert_ms': interval_ms(alarm_ns, freeze),
                   'last_capture_to_alert_ms': interval_ms(alarm_ns, cached.captured_ns if cached else None),
                   'over_deadline_ms': interval_ms(alarm_ns, cached.captured_ns + deadline_ns if cached else None)},
        'restart': {'process_spawn_to_fast_ms': interval_ms(restart_fast, boot_ns),
                    'first_send_to_fast_ms': interval_ms(restart_fast, restart),
                    'first_send_to_admission_ms': interval_ms(first_ns(accepted, 'restart'), restart)},
        'pressure': pressure,
    }
    meta = folder / 'manifest.json'
    manifest = {}
    if meta.is_file():
        manifest = json.loads(meta.read_text(encoding='utf-8'))
        if not manifest.get('complete') or manifest.get('deadline_ms') != deadline_ns / 1e6:
            raise ValueError(f'{folder}: incomplete run or deadline differs from manifest')
        result['manifest'] = manifest
    result['restart'].update(restart_audit(manifest, launched, sent, restart_fast))
    result['use'] = {reader: point_of_use(events, reader, deadline_ns, 'use_guard' in manifest)
                     for reader in ('fast', 'slow')}
    stats = folder / 'resources.csv'
    if stats.is_file():
        by_role = collections.defaultdict(list)
        with stats.open(encoding='utf-8', newline='') as stream:
            for r in csv.DictReader(stream):
                by_role[r['role']].append((int(r['at_ns']), int(r['cpu_ns']), int(r['rss_bytes'])))
        resources = {}
        for role, samples in by_role.items():
            samples.sort()
            elapsed = samples[-1][0] - samples[0][0]
            cpu_diff = samples[-1][1] - samples[0][1]
            if cpu_diff < 0:
                raise ValueError(f'{folder}: CPU counter reset for {role}')
            resources[role] = {
                'samples': len(samples), 'window_s': elapsed / 1e9,
                'mean_cpu_pct_one_core': 100 * cpu_diff / elapsed if elapsed > 0 else None,
                'rss_mib': distribution(x[2] / 1048576 for x in samples),
            }
        result['resources'] = resources
    return result


def check(result, mode, baseline=False, axis='gateway'):
    errors = []
    scenarios = result['scenarios']
    gateway = result['gateway']
    manifest = result.get('manifest')
    if manifest:
        if 'slow_depth' in manifest:
            depth = manifest['slow_depth']
            if (not isinstance(depth, int) or not 1 <= depth <= 16 or
                    manifest.get('observed_depths') != {'fast': 16, 'slow': depth}):
                errors.append('DDS reader depths do not match the requested settings')
        if manifest['scenario'] != mode:
            errors.append('wrong workload for this check')
        if manifest['mode'] != ('passthrough' if baseline and axis == 'gateway' else 'gate'):
            errors.append('run manifest disagrees with assigned arm')
        if 'use_guard' in manifest:
            guard = manifest['use_guard']
            if guard not in ('on', 'off') or not manifest.get('dds_matched_before_provider'):
                errors.append('missing reader match or invalid point-of-use mode')
            for reader, use in result['use'].items():
                if guard == 'on' and use['accepted_past_deadline']:
                    errors.append(f'{reader}: overdue sample accepted at point of use')
                if guard == 'off' and use['accepted'] != use['n']:
                    errors.append(f'{reader}: unguarded use did not accept every callback')
                if use['n'] == 0:
                    errors.append(f'{reader}: no point-of-use evidence')
        if mode == 'pressure' and result['pressure']['send']['n'] != manifest['pressure_count']:
            errors.append('producer did not emit the requested count')
        if mode == 'smoke':
            expected = {'stationary': 30, 'freeze': 25, 'restart': 30, 'late_old': 2}
            if {k: v['send'] for k, v in scenarios.items()} != expected:
                errors.append('smoke source did not emit its full 87-event workload')
            if result['restart']['process_spawn_to_fast_ms'] is None:
                errors.append('missing provider restart or recovery evidence')
    if gateway['unaccounted_slot_outcomes']:
        errors.append('accepted sample without a publish, replacement, or expired-in-queue outcome')
    if mode == 'pressure':
        if set(scenarios) != {'pressure'}:
            errors.append('mixed or missing pressure workload')
        if any(result['pressure'][k]['n'] < 2 for k in ('send', 'receive', 'forward', 'fast', 'slow')):
            errors.append('pressure path must reach both readers; need at least two events per stage')
        if axis == 'consumer':
            use = result['use']
            expected = 'off' if baseline else 'on'
            if not manifest or manifest.get('use_guard') != expected:
                errors.append('wrong consumer guard for this arm')
            if not use['fast']['accepted']:
                errors.append('no fresh sample used by fast reader')
            if baseline and not use['slow']['accepted_past_deadline']:
                errors.append('late-use control did not reproduce a late acceptance')
            if not baseline and (not use['slow']['expired'] or use['slow']['expired'] != use['slow']['n']):
                errors.append('slow guarded reader must expire all intentionally delayed callbacks')
        if axis == 'slow-depth':
            expected_depth = 16 if baseline else 1
            if not manifest or manifest.get('slow_depth') != expected_depth:
                errors.append(f'expected slow reader KeepLast({expected_depth})')
            if not manifest or manifest.get('use_guard') != 'on':
                errors.append('slow-depth control requires the use guard on both arms')
        return errors
    for scenario in ('stationary', 'freeze', 'restart', 'late_old'):
        row = scenarios.get(scenario)
        if not row or row['receive'] < 1:
            errors.append(f'missing {scenario} at gateway')
        elif row['send'] != row['receive']:
            errors.append(f'incomplete {scenario} ingress')
        elif row['truth'] == 'fresh' and not row['fast']:
            errors.append(f'fast listener received no {scenario} data')
    if gateway['fresh_rejected']:
        errors.append('fresh samples rejected')
    if baseline:
        if not gateway['stale_received'] or gateway['stale_accepted'] != gateway['stale_received']:
            errors.append('passthrough did not admit all stale samples')
        for name in ('freeze', 'late_old'):
            if not scenarios.get(name, {}).get('fast'):
                errors.append(f'passthrough: fast listener did not observe {name}')
    else:
        if gateway['stale_accepted']:
            errors.append('stale samples admitted')
        if result['decisions'].get('duplicate', 0) != scenarios.get('freeze', {}).get('receive', 0):
            errors.append('freeze was not classified as duplicate')
        if result['decisions'].get('older_epoch', 0) != scenarios.get('late_old', {}).get('receive', 0):
            errors.append('late sample was not rejected as an older epoch')
        if result['freeze']['alerts_in_window'] != 1:
            errors.append('expected one freeze alert before the restart')
        elif not result['freeze']['replays_received_after_alert']:
            errors.append('freeze alert not proven while replay traffic was still arriving')
        margin = result['freeze']['over_deadline_ms']
        if margin is not None and margin < 0:
            errors.append('premature freeze alert')
    return errors


def compare(candidate, baseline, deadline, workload=None, axis='gateway', restart=None):
    if axis in ('consumer', 'slow-depth') and workload != 'pressure':
        raise ValueError(f'{axis} axis requires a pressure workload')
    if restart is not None and workload != 'smoke':
        raise ValueError('an expected restart mode requires --check smoke')
    result = {'schema': 4, 'axis': axis, 'runs': {}, 'errors': []}
    for role, folder in [('candidate', candidate), ('baseline', baseline)]:
        if folder is None:
            continue
        run = result['runs'][role] = summarize(folder, deadline)
        if restart is not None and run['restart']['mode'] != restart:
            result['errors'].append(f'{role}: expected a {restart} restart')
        if workload:
            result['errors'].extend(f'{role}: {e}' for e in check(run, workload, role == 'baseline', axis))
    if baseline:
        names = {v['trace_sha256'] for v in result['runs'].values()}
        result['same_logical_trace'] = len(names) == 1
        if len(names) != 1:
            result['errors'].append('send traces differ in order, labels, sample IDs or capture reuse')
        manifests = [v.get('manifest') for v in result['runs'].values()]
        if any(manifests) and not all(manifests):
            result['errors'].append('one arm is missing a manifest')
        elif all(manifests):
            controls = ('requested_hz', 'slow_ms', 'pressure_count', 'deadline_ms', 'scenario',
                        'sha256', 'domain_id', 'rmw_requested', 'extra_settle_s', 'restart_mode',
                        'expected_fix_readers')
            treatment = {'gateway': 'mode', 'consumer': 'use_guard', 'slow-depth': 'slow_depth'}[axis]
            controls += tuple(k for k in ('mode', 'use_guard', 'slow_depth') if k != treatment)
            for key in controls:
                if manifests[0].get(key) != manifests[1].get(key):
                    result['errors'].append(f'workload mismatch: {key}')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--deadline-ms', required=True, type=float)
    parser.add_argument('--check', choices=('smoke', 'pressure'))
    parser.add_argument('--restart', choices=('clean', 'kill'), help='require a specific smoke restart')
    parser.add_argument('--axis', choices=('gateway', 'consumer', 'slow-depth'), default='gateway')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not math.isfinite(args.deadline_ms) or not 0 < args.deadline_ms <= 86_400_000:
        parser.error('deadline-ms must be in (0, 86400000]')
    deadline = int(args.deadline_ms * 1e6)
    try:
        result = compare(args.candidate, args.baseline, deadline, args.check, args.axis, args.restart)
    except (OSError, KeyError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(payload, encoding='utf-8')
    else:
        sys.stdout.write(payload)
    return 1 if result['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
