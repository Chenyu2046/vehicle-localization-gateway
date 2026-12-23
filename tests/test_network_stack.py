"""Small, synthetic negative controls for the offline wire-evidence checker only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import network_stack as wire  # noqa: E402


class WireEvidence(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='vlg-checker-stub-')
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        wire.save(self.folder / 'network-arm.json', {
            'mode': 'gate', 'receiver_exits': {'gateway': 0, 'fast': 0},
            'sha256': {'vlg_provider': 'a'*64}})
        for name in ('provider', 'provider_restart'):
            (self.folder / f'{name}.log').write_text('VLG_PRODUCTION_SENDER sha256='+'a'*64+'\n'+wire.ECHO+'\n')
        for name, role, suffix in [('gateway-profile', 'vlg-gateway', '3'),
                                   ('provider-template', 'vlg-provider', '2')]:
            wire.save(self.folder / f'{name}.json', {
                'routing': role, 'unicast': 'fd42:4500:64:32::' + suffix,
                'services': [] if suffix == '3' else [{'reliable': {'port': '50000'}}],
                'service-discovery': {'enable': 'true', 'protocol': 'udp', 'port': '30490',
                                      'multicast': 'ff02::114%2'}})
        self.run_summary = {
            'counts': {'receive': 87, 'fast_use': 60, 'fast': 60},
            'use': {'fast': {'accepted': 60, 'accepted_past_deadline': 0}},
            'scenarios': {k: {'send': n} for k, n in (
                ('stationary', 30), ('freeze', 25), ('restart', 30), ('late_old', 2))}}

    def check(self):
        return wire.check_network(self.folder, 'gate', self.run_summary)

    def test_second_epoch_needs_its_own_reliable_echo(self):
        self.assertEqual(self.check(), {'vlg_provider': 'a'*64})
        (self.folder / 'provider_restart.log').write_text('VLG_PRODUCTION_SENDER sha256='+'a'*64+'\n')
        with self.assertRaisesRegex(ValueError, 'probe echo'):
            self.check()

    def test_same_workload_from_fixture_does_not_count(self):
        (self.folder/'provider.log').write_text(wire.ECHO+'\n')
        with self.assertRaisesRegex(ValueError,'production provider'): self.check()

    def test_static_gateway_service_invalidates_discovery_evidence(self):
        path = self.folder / 'gateway-profile.json'
        profile = json.loads(path.read_text())
        profile['services'] = [{'service': '100'}]
        wire.save(path, profile)
        with self.assertRaisesRegex(ValueError, 'static service'):
            self.check()

    def test_missing_fast_consumer_delivery_invalidates_result(self):
        self.run_summary['counts'].update(fast_use=59, fast=59)
        with self.assertRaisesRegex(ValueError, '60 fresh'):
            self.check()
