"""Orchestrator tests with isolated stub processes. These are NOT transport results."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import benchmark, report  # noqa: E402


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
            axis='gateway', use_guard='on')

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


if __name__ == '__main__':
    unittest.main()
