"""Independent checks for the four isolated-router experiment; no Docker needed to replay."""
import argparse
import csv
import json
from pathlib import Path
import re

if __package__:
    from .multiwire_config import ROLES,SUBNET,addr,profile,routes
    from .routed_report import audit_routes,compare_senders,rows
else:
    from multiwire_config import ROLES,SUBNET,addr,profile,routes
    from routed_report import audit_routes,compare_senders,rows

ECHO="VLG_REMOTE_ECHO subscriber=0 request_client=17665 reliable=1 echo=match"


def need(condition,message):
    if not condition:raise ValueError(message)


def read(path):return json.loads(path.read_text())


def overlap(intervals):
    lower=max(x[0] for x in intervals);upper=min(x[1] for x in intervals)
    return max(0,upper-lower)


def actual_namespaces(data,image_id):
    roles=data["roles"];network=data["network_id"]
    need(set(roles)==set(ROLES) and re.fullmatch("[0-9a-f]{64}",network),"incomplete Docker network identity")
    ns=set()
    for role,r in roles.items():
        need(r["running"] and r["image_id"]==image_id and r["ipv6"]==addr(role) and
             r["network_ids"]==[network] and r["port_bindings"]=={},"incorrect actual container topology: "+role)
        need(re.fullmatch("[0-9a-f]{64}",r["sandbox_id"]) and r["sandbox_id"] not in ns,"shared or missing actual network namespace")
        ns.add(r["sandbox_id"])
    return len(ns)


def audit(out):
    table=read(out/"routes.json");need(table==routes(),"unexpected route treatment")
    topology=read(out/"network-profile.json")
    need(topology["internal"] and topology["ipv6"] and topology["subnet"]==SUBNET,"not the expected private IPv6 network")
    namespaces=actual_namespaces(read(out/"container-topology.json"),topology["image_id"])
    need(read(out/"container-exits.json")=={"primary":137,"backup":0,"telemetry":0,"gateway":0},"unexpected container exit status")
    exits=read(out/"receiver-exits.json");need(exits=={"gateway":0,"nav":0,"other":0},"incomplete receiver shutdown")
    scope=re.compile(r"ff02::114%([1-9][0-9]*)")
    for role in ROLES:
        actual=read(out/(role+"-profile.json"));idx=scope.fullmatch(actual["service-discovery"]["multicast"])
        need(idx and actual==profile(table,role,int(idx.group(1))),"unexpected SD or wire binding: "+role)
    before=read(out/"before-health.json");after=read(out/"after-health.json")
    health=lambda s:{r["route"]:(r["state"],r["active_source"]) for r in s["routes"]}
    need(health(before)=={1:("valid",1),2:("valid",10)} and health(after)=={1:("degraded_backup",2),2:("valid",10)},
         "missing independent pre/post health")
    fault=read(out/"fault.json");t0,t1=fault["before_docker_kill_ns"],fault["after_docker_wait_ns"]
    need(fault["primary_running"] and fault["container_exit"]==137 and 0<t0<=t1,"no observed active SIGKILL interval")
    paths={};intervals=[];hashes=set()
    for role in ("primary","backup","telemetry"):
        ids=ROLES[role][2:];m=read(out/(role+"-executable.json"))
        need((m["route"],m["source"])==ids and re.fullmatch("[0-9a-f]{64}",m["sha256"]),"sender executable/identity")
        hashes.add(m["sha256"])
        need(ECHO in (out/(role+".log")).read_text().splitlines(),"missing remote TCP handshake: "+role)
        path=out/(role+".csv");paths[ids]=path
        with path.open(newline="") as f:q=[int(r["captured_ns"]) for r in csv.DictReader(f) if r["kind"]=="send"]
        need(len(q)>=10 and q==sorted(q),"incomplete or unsorted source "+role)
        intervals.append((min(q),min(max(q),t0)))
        if role=="primary":need(0<=t0-max(v for v in q if v<=t0)<200000000,"primary not demonstrably sending before kill")
    need(len(hashes)==1,"different sender builds");together=overlap(intervals)
    need(together>=250000000,"providers did not overlap before fault")
    gateway=out/"gateway.routed.csv"
    result=audit_routes(gateway,{"nav":out/"nav.routed.csv","telemetry":out/"other.routed.csv"},{1:200,2:200},{1:[1,2]})
    need(not result["errors"],str(result["errors"]))
    coverage,n=compare_senders(gateway,paths,{(1,1):out/"primary.offers.csv"},{(1,1)})
    need(n==0,"unaccounted received origin")
    pre=[r for r in rows(gateway) if r["kind"]=="receive" and r["route"]==1 and r["source"]==1 and r["outcome"]=="accepted"]
    switches=[r for r in result["transitions"] if r["at_ns"]>=t0 and (r["route"],r["previous_source"],r["active_source"])==(1,1,2)]
    need(len(switches)==1,"missing or repeated handover after actual kill");at=switches[0]["at_ns"]
    nav=[r for r in rows(out/"nav.routed.csv") if r["kind"]=="use" and r["outcome"]=="accepted"]
    other=[r for r in rows(out/"other.routed.csv") if r["kind"]=="use" and r["outcome"]=="accepted"]
    need(all(r["route"]==1 and r["source"] in (1,2) for r in nav),"cross-delivery on GNSS topic")
    need(all(r["route"]==2 and r["source"]==10 for r in other),"cross-delivery on telemetry topic")
    need(any(r["source"]==1 and r["at_ns"]<t0 for r in nav),"no pre-fault primary use")
    backups=[r for r in nav if r["source"]==2 and r["origin_epoch"]==1 and r["at_ns"]>=at]
    need(backups and any(r["origin_epoch"]==8 for r in pre),"lower-epoch backup not actually used")
    first=backups[0]["at_ns"]
    early=[r for r in other if t0-500000000<=r["at_ns"]<t0]
    late=[r for r in other if first<=r["at_ns"]<first+500000000]
    need(early and late,"other route did not span primary failure and first backup use")
    return {"integrity_passed":True,"scope":"one real Linux host, four isolated IPv6 Docker namespaces, UDP-SD/TCP, synthetic GNSS",
            "actual_network_namespaces":namespaces,"container_image":topology["image_id"],"sender_sha256":hashes.pop(),"three_sender_overlap_ms":together/1e6,
            "kill_request_to_accepted_backup_ms":(first-t0)/1e6,
            "docker_kill_command_and_wait_ms":(t1-t0)/1e6,
            "last_primary_capture_to_detection_ms":(at-max(r["captured_ns"] for r in pre if r["at_ns"]<=at))/1e6,
            "telemetry_accepted_in_500ms_before_kill":len(early),"telemetry_accepted_in_500ms_after_backup_use":len(late),
            "source_receipts":coverage,"routes":result["routes"],"consumers":result["consumers"]}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("out",type=Path)
    print(json.dumps(audit(p.parse_args().out),indent=2,sort_keys=True))
