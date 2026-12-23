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


class WireProfileSerialization(unittest.TestCase):
    def test_real_serialized_profiles_define_reliable_events_before_group_references(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools import multiwire
        with TemporaryDirectory() as name, patch.object(multiwire,"OUT",Path(name)), patch.object(multiwire.socket,"if_nametoindex",return_value=8):
            (Path(name)/"routes.json").write_text(json.dumps(routes()))
            for role in ("primary","backup","telemetry"):
                env=multiwire.base(role)
                service=json.loads(Path(env["VSOMEIP_CONFIGURATION"]).read_text())["services"][0]
                keys=list(service);self.assertLess(keys.index("events"),keys.index("eventgroups"))
                self.assertEqual(service["events"][0]["is_reliable"],"true")
