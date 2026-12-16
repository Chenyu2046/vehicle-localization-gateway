#!/usr/bin/env python3
"""Launch an isolated single-host SOME/IP → ROS 2 demonstration; persist raw events."""
import argparse
import csv
import hashlib
import json
import os
import platform
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOW = time.monotonic_ns


class Child:
    """Only supervise our own children. wait4 keeps lifetime rusage even without /proc."""
    def __init__(self, role, exe, env, out, stack):
        self.role = role
        self.stderr = out / f'{role}.log'
        self.started = NOW()
        self.p = subprocess.Popen(
            [str(exe)], stdin=subprocess.DEVNULL, env=env,
            stdout=stack.enter_context((out / f'{role}.csv').open('x', encoding='utf-8')),
            stderr=stack.enter_context(self.stderr.open('x', encoding='utf-8')))
        self.pid = self.p.pid
        self.rusage = None
        self.expected_exit = 0

    def poll(self):
        if self.p.returncode is None:
            found, status, usage = os.wait4(self.pid, os.WNOHANG)
            if found:
                self.p.returncode = os.waitstatus_to_exitcode(status)
                observed = NOW()
                duration = (observed - self.started) / 1e9
                self.rusage = {'role': self.role, 'seconds': duration,
                               'mean_cpu_pct_one_core': 100.0 * (usage.ru_utime + usage.ru_stime) / duration,
                               'peak_rss_mib': usage.ru_maxrss / 1024, 'exit_code': self.p.returncode,
                               'expected_exit_code': self.expected_exit, 'exit_observed_ns': observed}
        return self.p.returncode

    def sample(self, writer):
        # Linux kernel ticks and resident pages. Not all container sandboxes mount /proc.
        try:
            stat = Path(f'/proc/{self.pid}/stat').read_text().rsplit(')', 1)[1].split()
            ticks = int(stat[11]) + int(stat[12])
            rss = int(stat[21]) * os.sysconf('SC_PAGE_SIZE')
            writer.writerow([self.role, NOW(), ticks * 10**9 // os.sysconf('SC_CLK_TCK'), rss])
        except (OSError, IndexError, ValueError):
            return

    def signal_if_running(self, sig):
        if self.poll() is not None:
            return False
        # We own and exclusively reap the subprocess. Never target a process
        # group, a PID supplied by a caller, or a PID read from a log.
        if self.pid <= 0 or self.pid != self.p.pid:
            raise RuntimeError('invalid child PID')
        os.kill(self.pid, sig)
        return True

    def kill_after_phase1(self, out, audit):
        if self.role != 'provider' or self.poll() is not None:
            raise RuntimeError('phase1 provider is not running')
        with (out / 'provider.csv').open(encoding='utf-8', newline='') as stream:
            rows = list(csv.DictReader(stream))
        expected = ['stationary'] * 30 + ['freeze'] * 25
        if ([r.get('scenario') for r in rows] != expected or any(r.get('kind') != 'send' for r in rows)):
            raise RuntimeError('phase1 not flushed: require 30 stationary and 25 freeze sends before kill')
        audit['signal_at_ns'] = NOW()
        if not self.signal_if_running(signal.SIGKILL):
            raise RuntimeError('phase1 provider exited before controlled SIGKILL')
        self.expected_exit = -int(signal.SIGKILL)
        audit['signal_sent'] = 'SIGKILL'


def run(args):
    out = args.out.resolve()
    config = args.config.resolve(strict=True)
    executables = {name: (args.bin_dir / ('vlg_' + name)).resolve(strict=True)
                   for name in ('provider', 'gateway', 'listener')}
    # If the caller already has output, never mix a new run with it.
    out.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, 'VSOMEIP_CONFIGURATION': str(config), 'VLG_MODE': args.mode,
           'ROS_DOMAIN_ID': str(args.domain), 'VLG_USE_GUARD': args.use_guard, 'VLG_EXPECT_READERS': '2',
           'VLG_HOLD_FOR_KILL': '0',
           'ROS_LOG_DIR': str(out / 'ros_logs'), 'VLG_REPLAY_FILE': str(out / 'replay.vlg'),
           'VLG_DEADLINE_MS': str(args.deadline_ms), 'VLG_RATE': str(args.rate),
           'VLG_COUNT': str(args.count)}
    # Humble's ROS_LOCALHOST_ONLY can override a SHM-only transport profile.
    profile = Path(env.get('FASTRTPS_DEFAULT_PROFILES_FILE', ROOT / 'deploy/fastdds-shm.xml'))
    profile = profile.resolve(strict=True)
    env.update(FASTRTPS_DEFAULT_PROFILES_FILE=str(profile), RMW_IMPLEMENTATION='rmw_fastrtps_cpp')
    env.pop('ROS_LOCALHOST_ONLY', None)
    env.pop('VLG_DDS_DEPTH', None)  # Only the slow reader may receive an override.
    try:
        load_avg = list(os.getloadavg())
    except OSError:
        load_avg = None
    manifest = {
        'mode': args.mode, 'scenario': args.scenario, 'deadline_ms': args.deadline_ms,
        'restart_mode': args.restart if args.scenario == 'smoke' else 'none',
        'use_guard': args.use_guard, 'dds_matched_before_provider': False,
        'expected_fix_readers': 2,
        'slow_depth': args.slow_depth, 'observed_depths': {},
        'extra_settle_s': args.discovery_s,
        'requested_hz': args.rate, 'slow_ms': args.slow_ms,
        'pressure_count': args.count if args.scenario == 'pressure' else None,
        'domain_id': args.domain, 'system': platform.system(), 'machine': platform.machine(),
        'kernel': platform.release(), 'logical_cpu_count': os.cpu_count(),
        'affinity_count': len(os.sched_getaffinity(0)), 'load_avg': load_avg,
        'ros_distro': env.get('ROS_DISTRO'), 'rmw_requested': env.get('RMW_IMPLEMENTATION', 'default'),
        'clock': time.get_clock_info('monotonic').implementation, 'complete': False,
        'sha256': {key: hashlib.sha256(path.read_bytes()).hexdigest()
                   for key, path in {**executables, 'someip_config': config, 'dds_profile': profile}.items()},
    }
    children = {}
    previous_sample_ns = 0
    with ExitStack() as files:
        process_log = csv.writer(files.enter_context((out / 'processes.csv').open('x', newline='')))
        process_log.writerow(['role', 'at_ns', 'pid'])
        resources = csv.writer(files.enter_context((out / 'resources.csv').open('x', newline='')))
        resources.writerow(['role', 'at_ns', 'cpu_ns', 'rss_bytes'])

        def start(role, binary, **overrides):
            child = Child(role, executables[binary], {**env, **overrides}, out, files)
            children[role] = child
            process_log.writerow([role, child.started, child.pid])
            return child

        def progress():
            nonlocal previous_sample_ns
            now = NOW()
            for proc in children.values():
                status = proc.poll()
                if status is not None:
                    if status != proc.expected_exit or not proc.role.startswith('provider'):
                        raise RuntimeError(f'{proc.role} exited unexpectedly ({status}); inspect {proc.stderr.name}')
                elif now - previous_sample_ns >= 100_000_000:
                    proc.sample(resources)
            if now - previous_sample_ns >= 100_000_000:
                previous_sample_ns = now

        def wait_for(predicate, seconds, message):
            end = time.monotonic() + seconds
            while True:
                progress()
                if predicate():
                    return
                if time.monotonic() >= end:
                    raise TimeoutError(message)
                time.sleep(0.02)

        def settle(seconds):
            end = time.monotonic() + seconds
            wait_for(lambda: time.monotonic() >= end, seconds + 1, 'settling timed out')

        try:
            start('gateway', 'gateway')
            start('fast', 'listener', VLG_LISTENER='fast', VLG_SLOW_MS='0')
            start('slow', 'listener', VLG_LISTENER='slow', VLG_SLOW_MS=str(args.slow_ms),
                  VLG_DDS_DEPTH=str(args.slow_depth))
            for role, proc in children.items():
                marker = b'VLG_GATEWAY_STARTED' if role == 'gateway' else b'VLG_LISTENER_STARTED'
                wait_for(lambda: marker in proc.stderr.read_bytes(), 12, f'{role} startup timeout')
                if role in ('fast', 'slow'):
                    target = 16 if role == 'fast' else args.slow_depth
                    markers = [line for line in proc.stderr.read_bytes().splitlines()
                               if line.startswith(b'VLG_DDS_DEPTH=')]
                    if markers != [f'VLG_DDS_DEPTH={target}'.encode()]:
                        raise RuntimeError(f'{role}: DDS did not confirm KeepLast({target})')
                    manifest['observed_depths'][role] = target
            wait_for(lambda: b'VLG_DDS_MATCHED' in children['gateway'].stderr.read_bytes(),
                     12, 'DDS timeout: gateway did not match both readers')
            manifest['dds_matched_before_provider'] = True
            settle(args.discovery_s)
            phases = (('provider', 'pressure'),) if args.scenario == 'pressure' else (
                ('provider', 'phase1'), ('provider_restart', 'phase2'))
            for role, phase in phases:
                kill = phase == 'phase1' and args.restart == 'kill'
                proc = start(role, 'provider', VLG_PHASE=phase, VLG_HOLD_FOR_KILL='1' if kill else '0')
                planned = args.count if phase == 'pressure' else 55
                if phase == 'phase1':
                    audit = manifest['phase1'] = {'pid': proc.pid, 'signal_sent': None}
                if kill:
                    def ready_to_kill():
                        if proc.poll() is not None:
                            raise RuntimeError('phase1 provider exited before controlled SIGKILL')
                        return b'VLG_PHASE1_READY_TO_KILL' in proc.stderr.read_bytes().splitlines()
                    wait_for(ready_to_kill, 18 + planned / args.rate, 'phase1 kill marker timeout')
                    audit['ready_at_ns'] = NOW()
                    proc.kill_after_phase1(out, audit)
                wait_for(lambda: proc.poll() is not None, 3 if kill else 18 + planned / args.rate,
                         f'{role} exit timeout')
                if proc.poll() != proc.expected_exit:
                    raise RuntimeError(f'{role} exited with {proc.poll()}, expected {proc.expected_exit}')
                if phase == 'phase1':
                    audit['exit_cause'] = 'controlled_sigkill' if kill else 'clean_exit'
                    settle(0.35)
            # Identical drain budget across all depths; don't shorten a depth-1 arm.
            settle(0.3 + 16 * args.slow_ms / 1000)
            manifest['complete'] = True
        finally:
            for proc in reversed(list(children.values())):
                proc.signal_if_running(signal.SIGTERM)
            end = time.monotonic() + 7
            while time.monotonic() < end and any(p.poll() is None for p in children.values()):
                time.sleep(0.02)
            for proc in children.values():
                proc.signal_if_running(signal.SIGKILL)
                if proc.poll() is None:
                    proc.p.wait(timeout=3)
            failures = [k for k, v in children.items() if v.poll() != v.expected_exit]
            if failures:
                manifest['complete'] = False
            manifest['lifetime'] = {k: v.rusage for k, v in children.items()}
            (out / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        if not manifest['complete']:
            raise RuntimeError('nonzero process exits: ' + ', '.join(failures))
    return manifest


def parse_args(paired=False):
    p = argparse.ArgumentParser(description='Run repeated paired gateway checks.' if paired else __doc__)
    p.add_argument('--bin-dir', type=Path, default=ROOT / 'build')
    p.add_argument('--config', type=Path, default=ROOT / 'transport/config/local.json')
    p.add_argument('--out', type=Path, required=True, help='New run directory, must not already exist')
    p.add_argument('--scenario', choices=('smoke', 'pressure'), default='smoke')
    p.add_argument('--restart', choices=('clean', 'kill'), default='clean',
                   help='smoke only: clean phase1 exit or a controlled SIGKILL after the freeze')
    if paired:
        p.add_argument('--repeats', type=int, default=5, help='A/B pairs, alternating AB then BA')
        p.add_argument('--axis', choices=('gateway', 'consumer', 'slow-depth'), default='gateway',
                       help='vary gateway policy, point-of-use guard, or slow reader depth (16 vs 1)')
    else:
        p.add_argument('--mode', choices=('gate', 'passthrough'), default='gate')
    p.add_argument('--deadline-ms', type=int, default=200)
    p.add_argument('--use-guard', choices=('on', 'off'), default='on',
                   help='point-of-use check on both gateway-axis arms')
    p.add_argument('--rate', type=int, help='target Hz (smoke: 50; pressure: 1000)')
    p.add_argument('--count', type=int, default=3000, help='pressure source sample count')
    p.add_argument('--slow-ms', type=int, default=25)
    p.add_argument('--slow-depth', type=int,
                   help='slow KeepLast depth, 1..16 (default 16); automatic for --axis slow-depth')
    p.add_argument('--domain', type=int, default=78)
    p.add_argument('--discovery-s', type=float, default=0,
                   help='extra settle delay after matching both readers (normally unnecessary)')
    args = p.parse_args()
    if args.restart == 'kill' and args.scenario != 'smoke':
        p.error('--restart kill is valid only for a smoke run')
    if args.rate is None:
        args.rate = 50 if args.scenario == 'smoke' else 1000
    if paired and not 1 <= args.repeats <= 100:
        p.error('repeats must be 1..100')
    if paired and args.scenario == 'smoke' and (args.rate != 50 or args.deadline_ms != 200):
        p.error('paired smoke has a fixed 50 Hz trace with a 200 ms capture deadline')
    if paired and args.axis == 'consumer' and (
            args.scenario != 'pressure' or args.slow_ms < args.deadline_ms or args.use_guard != 'on'):
        p.error('consumer axis requires pressure and slow-ms >= deadline-ms; guard varies automatically')
    if paired and args.axis == 'slow-depth' and (
            args.scenario != 'pressure' or args.slow_depth is not None or args.use_guard != 'on'):
        p.error('slow-depth axis requires pressure with use guard on; omit --slow-depth')
    if args.slow_depth is None:
        args.slow_depth = 16
    if not 1 <= args.slow_depth <= 16:
        p.error('slow-depth must be 1..16')
    if not (1 <= args.rate <= 20_000 and 1 <= args.count <= 1_000_000 and
            0 < args.deadline_ms <= 10_000 and 0 <= args.slow_ms <= 5_000 and
            0 <= args.domain <= 101 and 0 <= args.discovery_s <= 30):
        p.error('invalid rate, count, deadline, slow delay, domain, or discovery wait')
    return args


if __name__ == '__main__':
    try:
        run(parse_args())
    except (RuntimeError, OSError) as exc:
        sys.exit(str(exc))
