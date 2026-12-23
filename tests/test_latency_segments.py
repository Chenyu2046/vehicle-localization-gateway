import unittest
from tools.latency_segments import explain


def sample(seq, times):
    return dict(route=1,source=1,origin_epoch=8,origin_seq=seq,kind="terminal",outcome="forwarded",
                **dict(zip(("captured_ns","arrival_ns","decision_ns","at_ns"),times)))


class LatencySegmentsTest(unittest.TestCase):
    def test_one_frame_not_sum_of_disjoint_slow_stages(self):
        records=[sample(i,[0,1000*i,1000*i+1,1000*i+2]) for i in range(10,110)]
        records.extend([sample(9,[0,0,0,1000000]),{**sample(200,[0,0,0,1000000]),"outcome":"superseded"}])
        result=explain(reversed(records))
        self.assertEqual((result["nearest_rank"],result["origin_sequence"]),(99,108))
        self.assertAlmostEqual(result["publish_age_ms"],.108002)
        self.assertAlmostEqual(result["publish_age_ms"],sum(result[x] for x in
                     ("capture_to_ingress_callback_ms","ingress_callback_to_decision_ms","decision_to_dispatch_ms")))

    def test_reject_bad_or_absent_timeline(self):
        with self.assertRaisesRegex(ValueError,"monotonic"):explain([sample(10,[1,0,1,1])])
        with self.assertRaisesRegex(ValueError,"no forwarded"):explain([])
