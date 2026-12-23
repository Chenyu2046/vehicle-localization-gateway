import copy
import unittest
from tools.multiwire_config import ROLES,addr
from tools.multiwire_report import actual_namespaces


class ObservedTopology(unittest.TestCase):
    def setUp(self):
        network="f"*64;self.image="sha256:"+"b"*64
        self.data={"network_id":network,"roles":{role:{"running":True,"image_id":self.image,
            "network_ids":[network],"ipv6":addr(role),"sandbox_id":str(i+1)*64,"port_bindings":{}}
            for i,role in enumerate(ROLES)}}

    def test_requires_four_actual_private_namespaces(self):
        self.assertEqual(actual_namespaces(self.data,self.image),4)
        for field,bad in (("sandbox_id",self.data["roles"]["primary"]["sandbox_id"]),
                ("ipv6",addr("primary")),("network_ids",["x"*64]),("running",False),
                ("image_id","different"),("port_bindings",{"50000/tcp":[{"HostPort":"50000"}]})):
            with self.subTest(field=field):
                bad_data=copy.deepcopy(self.data);bad_data["roles"]["gateway"][field]=bad
                with self.assertRaises(ValueError):actual_namespaces(bad_data,self.image)
