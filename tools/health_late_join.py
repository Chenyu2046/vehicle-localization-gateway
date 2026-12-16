#!/usr/bin/env python3
"""Prove retained DDS health with no provider or new fix, using independent readers."""
import argparse
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
TOPIC = '/vlg/health'


def observe(output, domain, binary):
    output.mkdir(parents=True, exist_ok=False)
    os.environ.update(ROS_DOMAIN_ID=str(domain), RMW_IMPLEMENTATION='rmw_fastrtps_cpp',
                      FASTRTPS_DEFAULT_PROFILES_FILE=str(ROOT / 'deploy/fastdds-shm.xml'),
                      ROS_LOG_DIR=str(output / 'ros_logs'))
    os.environ.pop('ROS_LOCALHOST_ONLY', None)
    import rclpy
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from std_msgs.msg import String

    rclpy.init(args=[])
    node = rclpy.create_node('vlg_late_health_probe')
    records = {'witness': [], 'volatile': [], 'retained': []}
    marks = {}
    subscriptions = []
    stderr = output / 'gateway.log'
    csv_path = output / 'gateway.csv'

    def subscribe(role, durability):
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=durability)
        marks[role + '_created_ns'] = time.monotonic_ns()

        def receive(msg):
            records[role].append({'at_ns': time.monotonic_ns(), 'value': msg.data})
        subscriptions.append(node.create_subscription(String, TOPIC, receive, qos))

    def marker(name):
        return name in stderr.read_bytes().splitlines()

    def wait_for(check, why):
        until = time.monotonic() + 12
        while not check():
            if proc.poll() is not None:
                raise RuntimeError(f'gateway exited with {proc.returncode}; see gateway.log')
            if time.monotonic() >= until:
                raise TimeoutError(why)
            rclpy.spin_once(node, timeout_sec=0.05)

    # First prove that a real sample was published, not merely that stderr
    # contains a startup marker. Only then create the negative control.
    env = dict(os.environ, VLG_MODE='gate', VLG_EXPECT_READERS='0', VLG_EXPECT_HEALTH_READERS='2',
               VSOMEIP_CONFIGURATION=str(ROOT / 'transport/config/local.json'))
    try:
        subscribe('witness', DurabilityPolicy.TRANSIENT_LOCAL)
        with csv_path.open('x') as out, stderr.open('x') as err:
            proc = subprocess.Popen([str(binary)], stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env)
            try:
                wait_for(lambda: records['witness'] and marker(b'VLG_GATEWAY_STARTED'),
                         'no initial health sample')
                if records['witness'][0]['value'] != 'waiting' or marker(b'VLG_DDS_MATCHED'):
                    raise RuntimeError('unexpected initial state or extra reader')
                subscribe('volatile', DurabilityPolicy.VOLATILE)
                # The gateway requires two matched health readers. The retained
                # probe does not exist yet, so the volatile reader must be one.
                wait_for(lambda: marker(b'VLG_DDS_MATCHED'), 'volatile reader did not match')
                marks['two_readers_matched_ns'] = time.monotonic_ns()
                subscribe('retained', DurabilityPolicy.TRANSIENT_LOCAL)
                wait_for(lambda: records['retained'], 'late reader did not recover retained state')
                publishers = node.get_publishers_info_by_topic(TOPIC)
                if len(publishers) != 1 or publishers[0].node_name != 'vlg_gateway':
                    raise RuntimeError('expected a single isolated health publisher')
                # Drain already queued callbacks; the positive event and matched
                # endpoints, not a timeout, establish the observation window.
                until = time.monotonic() + 0.2
                while time.monotonic() < until:
                    rclpy.spin_once(node, timeout_sec=0.02)
                marks['observation_end_ns'] = time.monotonic_ns()
                if proc.poll() is not None:
                    raise RuntimeError('gateway disappeared during the observation')
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=7)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                    raise
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        (output / 'observations.json').write_text(
            json.dumps({'domain': domain, 'marks': marks, 'readers': records}, indent=2) + '\n')
    with csv_path.open(newline='') as stream:
        rows = csv.reader(stream)
        if next(rows, None) != 'kind,at_ns,epoch,sequence,captured_ns,decision,scenario'.split(',') or next(rows, None):
            raise RuntimeError('gateway produced data events without a provider, or CSV was missing')
    values = {k: [item['value'] for item in rows] for k, rows in records.items()}
    if proc.returncode or values != {'witness': ['waiting'], 'volatile': [], 'retained': ['waiting']}:
        raise RuntimeError(f'unexpected gateway exit or reader history: {proc.returncode}, {values}')
    print('PASS late health: waiting witnessed first, matched volatile empty, retained waiting; no fixes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--domain', type=int, default=82)
    parser.add_argument('--bin-dir', type=Path, default=ROOT / 'build')
    args = parser.parse_args()
    if not 0 <= args.domain <= 101:
        parser.error('domain must be 0..101')
    try:
        observe(args.out.resolve(), args.domain, (args.bin_dir / 'vlg_gateway').resolve(strict=True))
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
