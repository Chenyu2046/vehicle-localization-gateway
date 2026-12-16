import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import report  # noqa: E402


def fixture(folder, gate, origin):
    folder.mkdir()
    records = []

    def record(kind, offset, epoch, sequence, capture, decision, phase):
        records.append([kind, origin + offset, epoch, sequence, origin + capture, decision, phase])

    def sample(at, epoch, seq, capture, scenario, decision):
        truth = report.TRUTH[scenario]
        record('send', at, epoch, seq, capture, truth, scenario)
        result = decision if gate else 'accepted'
        record('receive', at + 1, epoch, seq, capture, result, scenario)
        if result == 'accepted':
            record('forward', at + 2, epoch, seq, capture, result, scenario)
            record('fast', at + 3, epoch, seq, capture, 'delivered', scenario)

    sample(10, 1, 0, 10, 'stationary', 'accepted')
    sample(20, 1, 1, 20, 'stationary', 'accepted')
    sample(30, 1, 1, 20, 'freeze', 'duplicate')
    sample(240, 1, 1, 20, 'freeze', 'duplicate')
    if gate:
        record('alert', 220, 1, 1, 20, 'stale', 'stationary')
    sample(300, 2, 0, 300, 'restart', 'accepted')
    sample(310, 1, 1, 20, 'late_old', 'older_epoch')
    with (folder / 'sample.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(report.FIELDS)
        writer.writerows(records)
    return records


class Comparison(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name)
        self.gate, self.passthrough = self.root / 'gate', self.root / 'passthrough'
        self.candidate = fixture(self.gate, True, 1000)
        fixture(self.passthrough, False, 9000)

    def compare(self):
        path = self.root / 'result.json'
        process = subprocess.run([sys.executable, str(ROOT / 'tools' / 'report.py'), str(self.gate),
                                  '--baseline', str(self.passthrough), '--deadline-ms', '0.0002',
                                  '--check', 'smoke', '--output', str(path)], capture_output=True, text=True)
        result = json.loads(path.read_text()) if path.is_file() else None
        return process, result

    def replace_trace(self, rows):
        with (self.gate / 'sample.csv').open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(report.FIELDS)
            writer.writerows(rows)

    def test_same_trajectory_independent_clocks(self):
        process, result = self.compare()
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertTrue(result['same_logical_trace'])
        self.assertEqual(result['runs']['baseline']['gateway']['stale_accepted'], 3)
        self.assertEqual(result['runs']['candidate']['gateway']['stale_accepted'], 0)
        self.assertEqual(result['runs']['candidate']['gateway']['fresh_rejected'], 0)
        self.assertEqual(result['runs']['candidate']['freeze']['over_deadline_ms'], 0)
        self.assertIsNone(result['runs']['baseline']['freeze']['last_capture_to_alert_ms'])
        self.assertEqual(result['runs']['candidate']['restart']['first_send_to_fast_ms'], 0.000003)

    def test_reject_re_stamped_freeze(self):
        for row in self.candidate:
            if row[-1] == 'freeze':
                row[4] += 1
        self.replace_trace(self.candidate)
        with self.assertRaisesRegex(ValueError, 're-stamped'):
            report.summarize(self.gate, 200)

    def test_id_replays_and_expired_packets_are_different(self):
        result = report.summarize(self.passthrough, 200)
        self.assertEqual(result['gateway']['stale_accepted'], 3)
        self.assertEqual(result['gateway']['stale_accepted_past_deadline'], 2)
        self.assertEqual(result['gateway']['fast_past_deadline'], 2)
        self.assertEqual(result['gateway']['fresh_rejected_within_deadline'], 0)

    def test_require_stale_delivery_on_baseline(self):
        base = report.summarize(self.passthrough, 200)
        base['scenarios']['late_old']['fast'] = 0
        self.assertIn('passthrough: fast listener did not observe late_old',
                      report.check(base, 'smoke', baseline=True))

    def test_alarm_during_provider_downtime_does_not_prove_live_freeze(self):
        for row in self.candidate:
            if row[0] == 'alert':
                row[1] = 1290
        self.replace_trace(self.candidate)
        process, result = self.compare()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('candidate: freeze alert not proven while replay traffic was still arriving',
                      result['errors'])

    def test_planned_restart_validation(self):
        events = [e for e in report.parse_file(self.gate / 'sample.csv') if e.kind == 'send']
        launches = {'provider': (1000, 44), 'provider_restart': (1290, 49)}
        meta = {'scenario': 'smoke', 'restart_mode': 'kill',
                'phase1': {'pid': 44, 'exit_cause': 'controlled_sigkill', 'signal_sent': 'SIGKILL',
                           'ready_at_ns': 1250, 'signal_at_ns': 1260},
                'lifetime': {'provider': {'exit_code': -9, 'expected_exit_code': -9, 'exit_observed_ns': 1270},
                             'provider_restart': {'exit_code': 0}}}
        rec = report.restart_audit(meta, launches, events, 1303)
        self.assertEqual(rec['signal_to_fast_ms'], 0.000043)
        self.assertEqual(rec['exit_observed_to_spawn_ms'], 0.000020)
        meta['phase1']['signal_at_ns'] = 1280
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            report.restart_audit(meta, launches, events, 1303)
        meta['lifetime']['provider']['exit_code'] = 0
        with self.assertRaisesRegex(ValueError, 'does not match'):
            report.restart_audit(meta, launches, events, 1303)

    def test_alarm_is_for_the_frozen_sample(self):
        for record in self.candidate:
            if record[0] == 'alert':
                record[3] += 1
        self.replace_trace(self.candidate)
        with self.assertRaisesRegex(ValueError, 'different sample'):
            report.summarize(self.gate, 200)

    def test_restart_must_reset_sequence_and_advance_epoch(self):
        for record in self.candidate:
            if record[-1] == 'restart':
                record[3] = 2
        self.replace_trace(self.candidate)
        with self.assertRaisesRegex(ValueError, 'reset sequence'):
            report.summarize(self.gate, 200)

    def test_do_not_credit_missing_gateway_traffic(self):
        del self.candidate[next(i for i, row in enumerate(self.candidate)
                                if row[0] == 'receive' and row[-1] == 'freeze')]
        self.replace_trace(self.candidate)
        process, result = self.compare()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('candidate: incomplete freeze ingress', result['errors'])

    def test_false_trajectory_match_fails(self):
        self.replace_trace([e for e in self.candidate if e[1] not in (1030, 1031)])
        process, result = self.compare()
        self.assertNotEqual(process.returncode, 0)
        self.assertFalse(result['same_logical_trace'])

    def test_drop_unattributed_and_reject_extra_output(self):
        self.replace_trace([*self.candidate, self.candidate[-1]])
        with self.assertRaisesRegex(ValueError, 'unmatched or excess'):
            report.summarize(self.gate, 200)

    def test_pressure_accounting_and_cpu(self):
        rows = []
        for seq in range(10):
            ts = 10**9 * (seq + 1)
            for kind, label, lag in [('send', 'fresh', 0), ('receive', 'accepted', 1),
                                     ('forward', 'accepted', 2), ('fast', 'delivered', 3),
                                     ('slow', 'delivered', 4)]:
                if kind == 'slow' and seq % 2:
                    continue
                if seq == 8 and kind not in ('send', 'receive'):
                    if kind != 'forward':
                        continue
                    kind, label = 'replace', 'superseded'
                rows.append([kind, ts + lag * 1000, 3, seq, ts, label, 'pressure'])
        self.replace_trace(rows)
        (self.gate / 'resources.csv').write_text(
            'role,at_ns,cpu_ns,rss_bytes\ngateway,0,0,4096\ngateway,1000000000,500000000,8192\n')
        s = report.summarize(self.gate, 200_000_000)
        self.assertEqual(s['gateway']['slot_replacements'], 1)
        self.assertEqual(s['gateway']['forward_to_fast_gap'], 0)
        self.assertEqual(s['gateway']['forward_to_slow_gap'], 5)
        self.assertEqual(s['pressure']['fast']['events_per_s'], 8 / 9)
        self.assertEqual(s['pressure']['fast']['age_us']['p99'], 3)
        self.assertEqual(s['resources']['gateway']['mean_cpu_pct_one_core'], 50)
        self.assertEqual(report.check(s, 'pressure'), [])

    def test_percentiles_do_not_interpolate_or_zero_fill(self):
        self.assertIsNone(report.distribution([])['p99'])
        self.assertEqual(report.distribution(range(1, 101))['p95'], 95)
        self.assertEqual(report.distribution([1, 2, 3, 4])['p50'], 2)


if __name__ == '__main__':
    unittest.main()
