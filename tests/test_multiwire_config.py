import unittest
from tools.multiwire_config import ROLES, addr, profile, routes


class MultiWireConfigTest(unittest.TestCase):
    def test_receiver_knows_no_service_endpoints_and_sender_bindings_are_disjoint(self):
        table=routes();profiles={r:profile(table,r,7) for r in ROLES}
        self.assertEqual(len({addr(r) for r in ROLES}),4)
        self.assertEqual(len({p["applications"][0]["id"] for p in profiles.values()}),4)
        self.assertEqual(profiles["gateway"]["services"],[])
        endpoint=lambda r:tuple(int(profiles[r]["services"][0][k],16) for k in ("service","instance"))
        self.assertEqual([endpoint(r) for r in ("primary","backup","telemetry")],[(100,50),(100,51),(101,50)])
        self.assertTrue(all(p["service-discovery"]["multicast"]=="ff02::114%7" for p in profiles.values()))
        self.assertEqual({r["egress"]["fix_topic"] for r in table["routes"]},{"/vehicle/gnss/fix","/vehicle/telemetry/fix"})
    def test_requires_actual_scope(self):
        with self.assertRaises(ValueError):profile(routes(),"primary",0)
