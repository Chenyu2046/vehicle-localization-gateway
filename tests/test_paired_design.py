import tempfile
import unittest
from pathlib import Path
from tools.paired_design import exact_pairs, recorded_order, shared_inputs


class PairedDesignTest(unittest.TestCase):
    def test_order_requires_disjoint_nonempty_measured_windows(self):
        first = {"observation_start_ns": 4, "observation_end_ns": 6}
        second = {"observation_start_ns": 7, "observation_end_ns": 8}
        self.assertEqual(recorded_order([first, second]), 8)
        for arms, previous in (([second, first], 0), ([second], 8), ([first, first], 0)):
            with self.assertRaisesRegex(ValueError, "order"):
                recorded_order(arms, previous)

    def test_run_cannot_discard_an_extra_pair_silently(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pair-1").mkdir()
            exact_pairs(root, 1)
            (root / "pair-2").mkdir()
            with self.assertRaisesRegex(ValueError, "pair"):
                exact_pairs(root, 1)

    def test_transport_treatment_cannot_hide_in_route_equivalence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for arm in ("off", "on"):
                (root / arm).mkdir()
                (root / arm / "routes.json").write_text('{"scheduler":{"mode":"isolated"}}')
                (root / arm / "someip.json").write_text('{"port":1111}')
            shared_inputs(root, ("off", "on"))
            (root / "on" / "someip.json").write_text('{"port":9999}')
            with self.assertRaisesRegex(ValueError, "transport"):
                shared_inputs(root, ("off", "on"))
