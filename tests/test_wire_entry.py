import json, unittest
from tools.wire_entry import render
class WireProfileTest(unittest.TestCase):
    def test_substitute_only_link_local_scope(self):
        base={"unicast":"fd42::2","service-discovery":{"multicast":"ff02::114%@INDEX@"}}
        out=json.loads(render(json.dumps(base),4));self.assertEqual(out["unicast"],"fd42::2")
        self.assertEqual(out["service-discovery"]["multicast"],"ff02::114%4")
    def test_refuse_missing_scope(self):
        with self.assertRaises(ValueError):render('{"service-discovery":{"multicast":"ff02::114"}}',4)
