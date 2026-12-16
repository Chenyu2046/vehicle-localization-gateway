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

    def poll(self):
        if self.p.returncode is None:
            found, status, usage = os.wait4(self.pid, os.WNOHANG)
            if found:
                self.p.returncode = os.waitstatus_to_exitcode(status)
                duration = (NOW() - self.started) / 1e9
                self.rusage = {'role': self.role, 'seconds': duration,
                               'mean_cpu_pct_one_core': 100.0 * (usage.ru_utime + usage.ru_stime) / duration,
                               'peak_rss_mib': usage.ru_maxrss / 1024, 'exit_code': self.p.returncode}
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
        if self.poll() is None:
            os.kill(self.pid, sig)


def run(args):
    out = args.out.resolve()
    config = args.config.resolve(strict=True)
    executables = {name: (args.bin_dir / ('vlg_' + name)).resolve(strict=True)
                   for name in ('provider', 'gateway', 'listener')}
    # If the caller already has output, never mix a new run with it.
    out.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, 'VSOMEIP_CONFIGURATION': str(config), 'VLG_MODE': args.mode,
           'ROS_DOMAIN_ID': str(args.domain), 'VLG_USE_GUARD': args.use_guard, 'VLG_EXPECT_READERS': '2',
           'ROS_LOG_DIR': str(out / 'ros_logs'), 'VLG_REPLAY_FILE': str(out / 'replay.vlg'),
           'VLG_DEADLINE_MS': str(args.deadline_ms), 'VLG_RATE': str(args.rate),
           'VLG_COUNT': str(args.count)}
    # Humble's ROS_LOCALHOST_ONLY can override a SHM-only transport profile.
    profile = Path(env.get('FASTRTPS_DEFAULT_PROFILES_FILE', ROOT / 'deploy/fastdds-shm.xml'))
    profile = profile.resolve(strict=True)
    env.update(FASTRTPS_DEFAULT_PROFILES_FILE=str(profile), RMW_IMPLEMENTATION='rmw_fastrtps_cpp')
    env.pop('ROS_LOCALHOST_ONLY', None)
    try:
        load_avg = list(os.getloadavg())
    except OSError:
        load_avg = None
    manifest = {
        'mode': args.mode, 'scenario': args.scenario, 'deadline_ms': args.deadline_ms,
        'use_guard': args.use_guard, 'dds_matched_before_provider': False,
        'expected_fix_readers': 2,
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
                    if status or not proc.role.startswith('provider'):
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
            start('slow', 'listener', VLG_LISTENER='slow', VLG_SLOW_MS=str(args.slow_ms))
            for role, proc in children.items():
                marker = b'VLG_GATEWAY_STARTED' if role == 'gateway' else b'VLG_LISTENER_STARTED'
                wait_for(lambda: marker in proc.stderr.read_bytes(), 12, f'{role} startup timeout')
            wait_for(lambda: b'VLG_DDS_MATCHED' in children['gateway'].stderr.read_bytes(),
                     12, 'DDS timeout: gateway did not match both readers')
            manifest['dds_matched_before_provider'] = True
            settle(args.discovery_s)
            phases = (('provider', 'pressure'),) if args.scenario == 'pressure' else (
                ('provider', 'phase1'), ('provider_restart', 'phase2'))
            for role, phase in phases:
                proc = start(role, 'provider', VLG_PHASE=phase)
                planned = args.count if phase == 'pressure' else 55
                wait_for(lambda: proc.poll() is not None, 18 + planned / args.rate,
                         f'{role} timeout')
                if proc.poll():
                    raise RuntimeError(f'{role} exited with {proc.poll()}')
                if phase == 'phase1':
                    settle(0.35)
            # Drain at most the configured 16 samples kept by a slow DDS reader.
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
            failures = [k for k, v in children.items() if v.poll() != 0]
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
    if paired:
        p.add_argument('--repeats', type=int, default=5, help='A/B pairs, alternating AB then BA')
        p.add_argument('--axis', choices=('gateway', 'consumer'), default='gateway',
                       help='vary gateway policy, or vary only the listener guard with a fixed gateway')
    else:
        p.add_argument('--mode', choices=('gate', 'passthrough'), default='gate')
    p.add_argument('--deadline-ms', type=int, default=200)
    p.add_argument('--use-guard', choices=('on', 'off'), default='on',
                   help='point-of-use check on both gateway-axis arms')
    p.add_argument('--rate', type=int, help='target Hz (smoke: 50; pressure: 1000)')
    p.add_argument('--count', type=int, default=3000, help='pressure source sample count')
    p.add_argument('--slow-ms', type=int, default=25)
    p.add_argument('--domain', type=int, default=78)
    p.add_argument('--discovery-s', type=float, default=0,
                   help='extra settle delay after matching both readers (normally unnecessary)')
    args = p.parse_args()
    if args.rate is None:
        args.rate = 50 if args.scenario == 'smoke' else 1000
    if paired and not 1 <= args.repeats <= 100:
        p.error('repeats must be 1..100')
    if paired and args.scenario == 'smoke' and (args.rate != 50 or args.deadline_ms != 200):
        p.error('paired smoke has a fixed 50 Hz trace with a 200 ms capture deadline')
    if paired and args.axis == 'consumer' and (
            args.scenario != 'pressure' or args.slow_ms < args.deadline_ms or args.use_guard != 'on'):
        p.error('consumer axis requires pressure and slow-ms >= deadline-ms; guard varies automatically')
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
