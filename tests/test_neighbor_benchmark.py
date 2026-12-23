import tempfile, unittest
from pathlib import Path
from tools.neighbor_benchmark import order,summarize_batch
class NeighborTest(unittest.TestCase):
    def test_counterbalance(self):
        self.assertEqual(order(0),("shared_fifo","per_route_isolated"))
        self.assertEqual(order(1),order(0)[::-1]);self.assertEqual(order(2),order(0))
    def test_missing_evidence_cannot_pass(self):
        with tempfile.TemporaryDirectory() as p:
            with self.assertRaisesRegex(ValueError,"missing pair"):summarize_batch(Path(p),1)
