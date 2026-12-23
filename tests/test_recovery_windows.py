import unittest
from tools.soak_report import RecoveryWindows


class RecoveryWindowTest(unittest.TestCase):
    def setUp(self):
        self.faults=[{"case":"pause","fault_ns":10,"recovery_start_ns":20},{"case":"kill","fault_ns":40,"recovery_start_ns":50}]
        self.swaps=[[12,1,2,"stale"],[25,2,1,"back"],[42,1,2,"stale"],[55,2,1,"back"]]
        self.rec=RecoveryWindows(self.faults,self.swaps,0,60)

    def test_must_use_a_publication_from_this_restoration_before_next_injection(self):
        self.rec.use(2,13,15);self.rec.use(2,43,45);self.rec.use(1,56,58)
        self.rec.use(1,8,26) # delayed old-primary data at application use time
        with self.assertRaisesRegex(ValueError,"fault 0"):
            self.rec.report()
        self.rec.use(1,26,29)
        self.assertEqual(len(self.rec.report()),2)

    def test_extra_switches_cannot_hide_in_long_idle_periods(self):
        with self.assertRaisesRegex(ValueError,"unplanned"):
            RecoveryWindows(self.faults,[[2,1,2,"unexpected"],*self.swaps],0,60)

    def test_diagnostic_mode_preserves_all_unplanned_transitions_including_no_source(self):
        extra=[[2,1,0,"no source"],[4,0,2,"late fallback"],[7,2,1,"back"]]
        r=RecoveryWindows(self.faults,extra+self.swaps,0,60,require_clean=False)
        self.assertEqual(r.extra,extra)

    def test_no_future_dispatch(self):
        with self.assertRaisesRegex(ValueError,"predates"):self.rec.use(2,44,43)
