"""Orchestrator tests with isolated stub processes. These are NOT transport results."""
import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import audit_batch, benchmark, report  # noqa: E402


STUB = '''#!/usr/bin/env python3
import os, signal, sys
from pathlib import Path
name = Path(sys.argv[0]).name
def stop(sig, frame):
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
if ("ROS_LOCALHOST_ONLY" in os.environ or os.getenv("RMW_IMPLEMENTATION") != "rmw_fastrtps_cpp"
    or os.getenv("VLG_EXPECT_READERS") != "2"):
    sys.exit(3)
if name == "vlg_provider" and os.getenv("VLG_TEST_FAIL"):
    sys.exit(17)
print("kind,at_ns,epoch,sequence,captured_ns,decision,scenario")
if name == "vlg_provider" and os.getenv("VLG_PHASE") == "phase1":
    for i in range(30):
        print(f"send,{i},1,{i},{i},fresh,stationary")
    for i in range(24 if os.getenv("VLG_TEST_TRUNCATE") else 25):
        print(f"send,{30+i},1,29,29,stale,freeze")
    if os.getenv("VLG_HOLD_FOR_KILL") == "1" and not os.getenv("VLG_TEST_EARLY_EXIT"):
        sys.stdout.flush()
        print("VLG_PHASE1_READY_TO_KILL", file=sys.stderr, flush=True)
        signal.alarm(8)
        signal.pause()
    sys.exit(0)
if name == "vlg_provider" and os.getenv("VLG_PHASE") == "phase2" and os.getenv("VLG_HOLD_FOR_KILL") != "0":
    sys.exit(21)
for i in range(4):
    at = (i+1) * 1000000
    def emit(kind, delta, decision):
        print(f"{kind},{at+delta},3,{i},{at},{decision},pressure")
    if name == "vlg_gateway":
        emit("receive", 1, "accepted")
        emit("forward", 2, "accepted")
    elif name == "vlg_listener":
        emit(os.environ["VLG_LISTENER"], 3, "delivered")
        delay = 1000000 * int(os.environ["VLG_SLOW_MS"]) + 4
        late = delay >= 1000000 * int(os.environ["VLG_DEADLINE_MS"])
        verdict = "expired" if late and os.environ["VLG_USE_GUARD"] == "on" else "accepted"
        emit(os.environ["VLG_LISTENER"] + "_use", delay, verdict)
    else:
        emit("send", 0, "fresh")
if name != "vlg_provider":
    ready = "VLG_GATEWAY_STARTED" if name == "vlg_gateway" else "VLG_LISTENER_STARTED"
    if name == "vlg_listener":
        if os.environ["VLG_LISTENER"] == "fast" and "VLG_DDS_DEPTH" in os.environ:
            sys.exit(23)
        depth = "16" if os.getenv("VLG_TEST_IGNORE_DEPTH") else os.getenv("VLG_DDS_DEPTH", "16")
        print("VLG_DDS_DEPTH=" + depth, file=sys.stderr, flush=True)
    print(ready, file=sys.stderr, flush=True)
    if name == "vlg_gateway":
        print("VLG_DDS_MATCHED", file=sys.stderr, flush=True)
    signal.pause()
'''


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux child process accounting')
class Launcher(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        base = Path(store.name)
        for role in ('gateway', 'provider', 'listener'):
            exe = base / f'vlg_{role}'
            exe.write_text(STUB, encoding='utf-8')
            exe.chmod(0o700)
        cfg = base / 'stub-config'
        cfg.write_text('test-only', encoding='utf-8')
        environ = patch.dict(os.environ, {'FASTRTPS_DEFAULT_PROFILES_FILE': str(cfg),
                                         'ROS_LOCALHOST_ONLY': '1'})
        environ.start()
        self.addCleanup(environ.stop)
        self.args = argparse.Namespace(
            out=base / 'stub-runs', bin_dir=base, config=cfg, domain=78, repeats=2,
            scenario='pressure', deadline_ms=200, rate=1000, count=4, slow_ms=0, discovery_s=0,
            axis='gateway', use_guard='on', restart='clean', slow_depth=16)
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def test_counterbalanced_and_hash_checked(self):
        result = benchmark.benchmark(self.args)
        saved = json.loads((self.args.out / 'summary.json').read_text())
        self.assertTrue(result['complete'] and saved['complete'])
        self.assertEqual([v['order'] for v in saved['pairs']],
                         [['passthrough', 'gate'], ['gate', 'passthrough']])
        values = saved['metrics']['candidate']
        self.assertEqual(values['pressure.fast.n'], {'n': 2, 'min': 4, 'median': 4, 'max': 4})
        self.assertEqual(values['manifest.lifetime.gateway.peak_rss_mib']['n'], 2)
        self.assertEqual(values['pressure.fast.events_per_s']['median'], 1000.0)
        with self.assertRaises(FileExistsError):
            benchmark.benchmark(self.args)
        pair = self.args.out / 'pair-1'
        meta = pair / 'gate' / 'manifest.json'
        manifest = json.loads(meta.read_text())
        manifest['sha256']['gateway'] = 'wrong-binary'
        meta.write_text(json.dumps(manifest))
        altered = report.compare(pair / 'gate', pair / 'passthrough', 200000000, 'pressure')
        self.assertIn('workload mismatch: sha256', altered['errors'])
        manifest['complete'] = False
        meta.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            report.summarize(pair / 'gate', 200000000)

    def test_exit_fails_batch_and_reaps_healthy_children(self):
        with patch.dict(os.environ, {'VLG_TEST_FAIL': '1'}):
            with self.assertRaisesRegex(RuntimeError, 'provider'):
                benchmark.benchmark(self.args)
        saved = json.loads((self.args.out / 'summary.json').read_text())
        self.assertFalse(saved['complete'])
        self.assertNotIn('metrics', saved)
        self.assertEqual(len(saved['pairs']), 1)
        m = json.loads((self.args.out / 'pair-1/passthrough/manifest.json').read_text())
        self.assertFalse(m['complete'])
        self.assertEqual(m['lifetime']['provider']['exit_code'], 17)
        for role in ('fast', 'slow', 'gateway'):
            self.assertEqual(m['lifetime'][role]['exit_code'], 0)

    def test_consumer_axis_changes_only_the_use_guard(self):
        self.args.axis = 'consumer'
        self.args.repeats = 1
        self.args.deadline_ms = 1
        self.args.slow_ms = 2
        result = benchmark.benchmark(self.args)
        metrics = result['metrics']
        self.assertEqual(metrics['baseline']['use.slow.accepted_past_deadline']['median'], 4)
        self.assertEqual(metrics['candidate']['use.slow.accepted_past_deadline']['median'], 0)
        self.assertEqual(metrics['candidate']['use.slow.expired']['median'], 4)
        self.assertEqual(metrics['candidate']['use.fast.accepted']['median'], 4)
        for arm in ('guard-on', 'guard-off'):
            path = self.args.out / 'pair-1' / arm
            self.assertEqual(json.loads((path / 'manifest.json').read_text())['mode'], 'gate')
        on = self.args.out / 'pair-1/guard-on/slow.csv'
        on.write_text(on.read_text().replace('expired', 'accepted'))
        wrong = report.summarize(on.parent, 1000000)
        self.assertIn('slow: overdue sample accepted at point of use',
                      report.check(wrong, 'pressure', axis='consumer'))
        on.write_text('\n'.join(on.read_text().splitlines()[:-1]) + '\n')
        with self.assertRaisesRegex(ValueError, 'missing or extra'):
            report.summarize(on.parent, 1000000)

    def test_controlled_signal_is_limited_to_phase1_child(self):
        self.args.mode = 'gate'
        self.args.scenario = 'smoke'
        self.args.restart = 'kill'
        m = benchmark.run.run(self.args)
        self.assertTrue(m['complete'])
        self.assertEqual(m['phase1']['exit_cause'], 'controlled_sigkill')
        self.assertEqual(m['phase1']['signal_sent'], 'SIGKILL')
        self.assertLessEqual(m['phase1']['ready_at_ns'], m['phase1']['signal_at_ns'])
        for role, record in m['lifetime'].items():
            self.assertEqual(record['exit_code'], -9 if role == 'provider' else 0)
            self.assertEqual(record['exit_code'], record['expected_exit_code'])

    def test_only_slow_reader_depth_varies(self):
        self.args.axis = 'slow-depth'
        self.args.repeats = 1
        with patch.dict(os.environ, {'VLG_DDS_DEPTH': '7'}):
            result = benchmark.benchmark(self.args)
        self.assertEqual(result['pairs'][0]['order'], ('depth-16', 'depth-1'))
        for name in ('baseline', 'candidate'):
            m = result['metrics'][name]
            self.assertEqual(m['use.slow.accepted_age_us.p95']['n'], 1)
            self.assertEqual(m['use.fast.accepted_age_us.p99']['n'], 1)
        pair = self.args.out / 'pair-1'
        for arm, depth in [('depth-16', 16), ('depth-1', 1)]:
            manifest = json.loads((pair / arm / 'manifest.json').read_text())
            self.assertEqual(manifest['observed_depths'], {'fast': 16, 'slow': depth})
            self.assertEqual((manifest['mode'], manifest['use_guard']), ('gate', 'on'))
        manifest['observed_depths']['fast'] = 1
        (pair / 'depth-1/manifest.json').write_text(json.dumps(manifest))
        s = report.compare(pair / 'depth-1', pair / 'depth-16', 200000000, 'pressure', 'slow-depth')
        self.assertIn('candidate: DDS reader depths do not match the requested settings', s['errors'])

    def test_offline_auditor_rebuilds_counts_and_rejects_modified_summary_or_depth_log(self):
        self.args.axis = 'slow-depth'
        self.args.repeats = 1
        benchmark.benchmark(self.args)
        result = audit_batch.audit(self.args.out)
        self.assertEqual(result['verified_pairs'], 1)
        self.assertEqual(result['totals']['candidate']['use.slow.accepted'], 4)
        split = result['use_windows']['candidate']
        self.assertEqual(split['slow.during_send']['accepted'], 3)
        self.assertEqual(split['slow.after_last_send']['accepted'], 1)
        self.assertEqual(len(result['evidence_sha256']), 64)
        path = self.args.out / 'summary.json'
        original = path.read_text()
        altered = json.loads(original)
        altered['metrics']['baseline']['counts.slow']['median'] = 400
        path.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, 'statistics'):
            audit_batch.audit(self.args.out)
        path.write_text(original)
        log = self.args.out / 'pair-1/depth-1/slow.log'
        log.write_text('VLG_DDS_DEPTH=16\n')
        with self.assertRaisesRegex(ValueError, 'depth evidence'):
            audit_batch.audit(self.args.out)

    def test_depth_must_be_confirmed_at_runtime(self):
        self.args.slow_depth = 1
        self.args.mode = 'gate'
        with patch.dict(os.environ, {'VLG_TEST_IGNORE_DEPTH': '1'}):
            with self.assertRaisesRegex(RuntimeError, 'DDS did not confirm'):
                benchmark.run.run(self.args)
        m = json.loads((self.args.out / 'manifest.json').read_text())
        self.assertFalse(m['complete'])
        self.assertNotIn('provider', m['lifetime'])

    def test_early_exit_and_truncation_cannot_be_counted_as_controlled_kill(self):
        self.args.mode = 'gate'
        self.args.scenario = 'smoke'
        self.args.restart = 'kill'
        for env in ('VLG_TEST_EARLY_EXIT', 'VLG_TEST_TRUNCATE'):
            self.args.out = self.args.out.parent / env
            with self.subTest(env=env), patch.dict(os.environ, {env: '1'}):
                with self.assertRaisesRegex(RuntimeError, 'before controlled|not flushed'):
                    benchmark.run.run(self.args)
                m = json.loads((self.args.out / 'manifest.json').read_text())
                self.assertFalse(m['complete'])
                self.assertIsNone(m['phase1']['signal_sent'])
                self.assertNotIn('provider_restart', m['lifetime'])


if __name__ == '__main__':
    unittest.main()
