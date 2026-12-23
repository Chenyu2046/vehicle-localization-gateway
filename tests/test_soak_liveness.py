import unittest
from tools.soak_report import liveness_envelope
class LivenessEvidence(unittest.TestCase):
    def sample(self,t,p=11,rss=2048):return {"monotonic_ns":t*10**9,"gateway_pid":p,"rss_kib":rss,"disk_free_bytes":100000000}
    def test_real_intervals_and_observed_rss(self):
        rows=[self.sample(0),self.sample(5,rss=3072),self.sample(12,rss=2560)]
        result=liveness_envelope(rows,0,15*10**9,11)
        self.assertEqual(result["max_gap_seconds"],7);self.assertEqual(result["sampled_rss_max_mib"],3)
    def test_cannot_certify_disappearing_process_or_long_monitor_gap(self):
        for rows in ([self.sample(5,12)],[self.sample(1),self.sample(24)],[self.sample(2),self.sample(2)]):
            with self.assertRaises(ValueError):liveness_envelope(rows,0,25*10**9,11)
