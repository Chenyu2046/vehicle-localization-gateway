"""A reproducible private SD network: one gateway, two GNSS origins, one telemetry service."""
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SUBNET="fd42:4500:64:33::/64"
ROLES={"gateway":(3,0x4501,None,None),"primary":(2,0x4502,1,1),
       "backup":(4,0x4503,1,2),"telemetry":(5,0x4504,2,10)}


def addr(role):
    return "fd42:4500:64:33::"+str(ROLES[role][0])


def routes():
    result=json.loads((ROOT/"deploy/routes.example.json").read_text())
    # Use identity-bearing topics for this check. Typed output is verified separately.
    nav=result["routes"][0]["egress"]
    nav.update(fix_type="vlg2_string",fix_topic="/vehicle/gnss/fix",audit_topic="")
    return result


def profile(table,role,interface_index):
    if type(interface_index) is not int or interface_index<=0:
        raise ValueError("positive interface scope required")
    _,client,route,source=ROLES[role]
    name="vlg-gateway" if role=="gateway" else "vlg-"+role
    services=[]
    if route is not None:
        r,=[r for r in table["routes"] if r["route_id"]==route]
        spec,=[s["someip"] for s in r["sources"] if s["source_id"]==source]
        event=hex(spec["event"])
        services.append({"service":hex(spec["service"]),"instance":hex(spec["instance"]),
                         "reliable":{"port":"50000","enable-magic-cookies":"false"},
                         "events":[{"event":event,"is_reliable":"true","is_field":"false"}],
                         "eventgroups":[{"eventgroup":hex(spec["eventgroup"]),"events":[event]}]})
    return {"network":name,"unicast":addr(role),"routing":name,"prefix":"64",
            "applications":[{"name":name,"id":hex(client),"threads":"2","max_dispatchers":"0"}],
            "logging":{"level":"info","console":"false","dlt":"false","file":{"enable":"true","path":"/evidence/"+role+"-vsomeip.log"}},"services":services,
            "service-discovery":{"enable":"true","protocol":"udp","port":"30490",
                "multicast":f"ff02::114%{interface_index}","ttl":"3","initial_delay_min":"10",
                "initial_delay_max":"30","repetitions_base_delay":"50","repetitions_max":"3",
                "cyclic_offer_delay":"500","request_response_delay":"50"}}
