import unittest
from tools.routed_report import ActiveSourceLedger
class SourceValidationTest(unittest.TestCase):
    def swap(self,s,a,b):s.check(dict(kind="transition",route=1,previous_source=a,active_source=b))
    def send(self,s,a):s.check(dict(kind="terminal",outcome="forwarded",route=1,source=a))
    def test_only_selected_source_may_publish(self):
        s=ActiveSourceLedger({1:{1,9}});self.swap(s,0,1);self.send(s,1);self.swap(s,1,9)
        with self.assertRaisesRegex(ValueError,"inactive source"):self.send(s,1)
        self.send(s,9);self.swap(s,9,0)
        with self.assertRaisesRegex(ValueError,"inactive source"):self.send(s,9)
    def test_discontinuous_or_unknown_source_fails(self):
        s=ActiveSourceLedger({1:{1,9}})
        for a,b in ((9,1),(0,0),(0,4)):
            with self.assertRaisesRegex(ValueError,"broken active-source chain"):self.swap(s,a,b)
        self.swap(s,0,9);self.send(s,9)
