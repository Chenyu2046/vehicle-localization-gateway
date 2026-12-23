#!/usr/bin/env python3
"""Optional private two-router experiment. Start with bash deploy/verify-network.sh."""
import argparse
from contextlib import ExitStack
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__:
    from . import report
else:
    import report

ROOT = Path(__file__).resolve().parents[1]
ECHO = 'VLG_REMOTE_ECHO subscriber=0 request_client=17665 reliable=1 echo=match'


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def inside(mode):
    # Docker creates a fresh writable bind mount and a private /dev/shm.
    out = Path('/evidence')
    profile = ROOT / 'deploy/fastdds-shm.xml'
    entry = ROOT / 'tools/wire_entry.py'
    provider = ROOT / 'build/vlg_provider'
    listener = ROOT / 'build/vlg_listener'
    gateway = ROOT / 'build/vlg_gateway'
    env = dict(os.environ, ROS_DOMAIN_ID='84', RMW_IMPLEMENTATION='rmw_fastrtps_cpp',
               FASTRTPS_DEFAULT_PROFILES_FILE=str(profile), ROS_LOG_DIR=str(out / 'ros_logs'),
               VLG_MODE=mode, VLG_EXPECT_READERS='1', VLG_EXPECT_HEALTH_READERS='0',
               VLG_LISTENER='fast', VLG_SLOW_MS='0', VLG_DEADLINE_MS='200', VLG_USE_GUARD='on')
    env.pop('ROS_LOCALHOST_ONLY', None)
    children = {}
    with ExitStack() as files:
        def start(name, *command):
            children[name] = subprocess.Popen(
                command, env=env, stdin=subprocess.DEVNULL,
                stdout=files.enter_context((out / f'{name}.csv').open('xb')),
                stderr=files.enter_context((out / f'{name}.log').open('xb')))

        def wait_for(test, seconds, reason):
            deadline = time.monotonic() + seconds
            while True:
                for name, proc in children.items():
                    if proc.poll() is not None:
                        raise RuntimeError(f'{name} exited early ({proc.returncode})')
                if test():
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError(reason)
                time.sleep(0.02)

        def ready():
            gw = (out / 'gateway.log').read_bytes().splitlines()
            rx = (out / 'fast.log').read_bytes().splitlines()
            return (b'VLG_GATEWAY_STARTED' in gw and b'VLG_DDS_MATCHED' in gw and
                    b'VLG_LISTENER_STARTED' in rx and b'VLG_DDS_DEPTH=16' in rx)

        try:
            start('gateway', sys.executable, str(entry), 'gnss-gateway')
            start('fast', listener)
            wait_for(ready, 15, 'ROS reader readiness timeout')
            (out / 'gateway-profile.json').write_bytes(Path('/tmp/vlg-wire.json').read_bytes())
            (out / 'provider-template.json').write_bytes(Path('/provider.in').read_bytes())
            (out / 'stack-ready').touch(exist_ok=False)
            wait_for((out / 'senders-complete').exists, 65, 'sender orchestration timeout')
            drain = time.monotonic() + 0.5
            wait_for(lambda: time.monotonic() >= drain, 2, 'drain timeout')
        finally:
            for proc in reversed(list(children.values())):
                if proc.poll() is None:
                    proc.terminate()
            for proc in children.values():
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        exits = {k: p.returncode for k, p in children.items()}
        if any(exits.values()):
            raise RuntimeError(f'network receiver shutdown failed: {exits}')
    save(out / 'network-arm.json', {
        'mode': mode, 'receiver_exits': exits,
        'sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in (entry, provider, gateway, listener, profile)},
    })


def check_network(folder, role, result):
    arm = json.loads((folder / 'network-arm.json').read_text())
    if arm['mode'] != role or arm['receiver_exits'] != {'gateway': 0, 'fast': 0}:
        raise ValueError(f'{role}: incomplete receiver lifecycle')
    gateway = json.loads((folder / 'gateway-profile.json').read_text())
    source = json.loads((folder / 'provider-template.json').read_text())
    if (gateway['services'] or gateway['unicast'] != 'fd42:4500:64:32::3'
            or source['unicast'] != 'fd42:4500:64:32::2'
            or source['services'][0]['reliable']['port'] != '50000'):
        raise ValueError(f'{role}: expected separate routers and no static service at the gateway')
    for profile, expected in ((gateway, 'vlg-gateway'), (source, 'vlg-provider')):
        sd = profile['service-discovery']
        if (profile['routing'] != expected or sd['enable'] != 'true' or sd['protocol'] != 'udp'
                or sd['port'] != '30490'):
            raise ValueError(f'{role}: SD/router mismatch')
    if not re.fullmatch(r'ff02::114%[1-9][0-9]*', gateway['service-discovery']['multicast']):
        raise ValueError(f'{role}: gateway multicast not bound to an interface scope')
    for name in ('provider', 'provider_restart'):
        lines=(folder / f'{name}.log').read_text().splitlines()
        if not re.fullmatch(r'[0-9a-f]{64}',arm['sha256'].get('vlg_provider','')) or f"VLG_PRODUCTION_SENDER sha256={arm['sha256']['vlg_provider']}" not in lines:
            raise ValueError(f'{role}/{name}: production provider fingerprint not found')
        if ECHO not in lines:
            raise ValueError(f'{role}/{name}: missing reliable probe echo')
    planned = {'stationary': 30, 'freeze': 25, 'restart': 30, 'late_old': 2}
    if {k: v['send'] for k, v in result['scenarios'].items()} != planned:
        raise ValueError(f'{role}: incomplete remote GNSS workload')
    if result['counts']['receive'] != 87 or result['counts']['fast_use'] != result['counts']['fast']:
        raise ValueError(f'{role}: incomplete ingress or use telemetry')
    if role == 'gate' and (result['counts']['fast'] != 60 or result['use']['fast']['accepted'] != 60):
        raise ValueError('gate: expected all 60 fresh samples at the actual consumer')
    if result['use']['fast']['accepted_past_deadline']:
        raise ValueError(f'{role}: overdue use at fast reader')
    return arm['sha256']


def check(out):
    if (out / 'network.txt').read_text().strip() != 'true true':
        raise ValueError('expected an internal IPv6 Docker network')
    result = report.compare(out / 'gate', out / 'passthrough', 200_000_000, 'smoke')
    if result['errors']:
        raise ValueError('; '.join(result['errors']))
    gate = check_network(out / 'gate', 'gate', result['runs']['candidate'])
    base = check_network(out / 'passthrough', 'passthrough', result['runs']['baseline'])
    if not gate or base != gate:
        raise ValueError('binaries or DDS profile changed between arms')
    result['scope'] = 'One host: two IPv6 routers, UDP SD + TCP, production gateway and fast DDS reader'
    result['sender'] = 'production vlg_provider (hash checked), two sequential sender containers, same IPv6 service address'
    result['receiver'] = 'one continuous gateway + fast reader per arm, shared-memory DDS'
    result['sha256'] = gate
    save(out / 'report.json', result)
    print('PASS: two IPv6 routers + ROS 2; 87/87 ingress per arm, gate fast use 60/60 fresh, 0/27 replay')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--inside', choices=('gate', 'passthrough'))
    operation.add_argument('--check', type=Path)
    args = parser.parse_args()
    try:
        if args.inside:
            inside(args.inside)
        else:
            check(args.check)
    except (OSError, KeyError, IndexError, RuntimeError, csv.Error, ValueError) as exc:
        sys.exit(f'network verification failed: {exc}')
