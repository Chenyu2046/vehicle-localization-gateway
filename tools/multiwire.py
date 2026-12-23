#!/usr/bin/env python3
"""Exercise production executables across four private IPv6 network namespaces."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

if __package__:
    from .multiwire_config import ROOT, ROLES, SUBNET, addr, profile, routes
else:
    from multiwire_config import ROOT, ROLES, SUBNET, addr, profile, routes

OUT=Path("/evidence")
NOW=time.monotonic_ns


def save(path,value,*,canonical=True):
    staging=path.with_suffix(path.suffix+".writing")
    staging.write_text(json.dumps(value,sort_keys=canonical,indent=2)+"\n")
    staging.replace(path)


def base(role):
    table=json.loads((OUT/"routes.json").read_text())
    p=profile(table,role,socket.if_nametoindex("eth0"))
    target=OUT/(role+"-profile.json")
    # The pinned vSomeIP parser resolves eventgroups while iterating its service
    # properties: do not sort eventgroups ahead of reliable event definitions.
    save(target,p,canonical=False)
    env=dict(os.environ,VSOMEIP_CONFIGURATION=str(target),VLG_ROUTES=str(OUT/"routes.json"),
             VLG_STRICT_AUDIT="1",ROS_DOMAIN_ID="87",RMW_IMPLEMENTATION="rmw_fastrtps_cpp",
             FASTRTPS_DEFAULT_PROFILES_FILE=str(ROOT/"deploy/fastdds-shm.xml"),ROS_LOG_DIR=str(OUT/"ros_logs"))
    env.pop("ROS_LOCALHOST_ONLY",None)
    return env


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sender(role):
    if role=="gateway":raise ValueError("not a sender role")
    env=base(role);_,_,route,source=ROLES[role]
    env.update(VLG_APP_NAME="vlg-"+role,VLG_ROUTE_ID=str(route),VLG_SOURCE_ID=str(source),
               VLG_ECHO_CLIENT=str(ROLES["gateway"][1]),VLG_SUBSCRIPTION_MODE="remote",VLG_PHASE="live",
               VLG_ORIGIN_EPOCH="8" if role=="primary" else "1",VLG_COUNT="0",
               VLG_ACTIVE_AFTER="10",VLG_RATE="200" if role=="telemetry" else "50")
    if role=="primary":env["VLG_OFFER_JOURNAL"]=str(OUT/"primary.offers.csv")
    binary=ROOT/"build/vlg_provider"
    save(OUT/(role+"-executable.json"),{"sha256":digest(binary),"route":route,"source":source})
    with (OUT/(role+".csv")).open("xb") as csv_file,(OUT/(role+".log")).open("xb") as stderr:
        os.dup2(csv_file.fileno(),1);os.dup2(stderr.fileno(),2)
    os.execve(str(binary),[str(binary)],env)


def receiver():
    env=base("gateway");children={}
    def wait_until(predicate,timeout):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            for role,p in children.items():
                if p.poll() is not None:raise RuntimeError(f"{role} exited early: {p.returncode}")
            if predicate():return
            time.sleep(.025)
        raise TimeoutError("receiver readiness or host deadline")
    def has(role,mark):return mark in (OUT/(role+".log")).read_text(errors="replace").splitlines()
    with contextlib.ExitStack() as files:
        def start(role,exe,**extra):
            binary=ROOT/"build"/("vlg_"+exe)
            children[role]=subprocess.Popen([binary],env={**env,**extra},stdin=subprocess.DEVNULL,
                    stdout=files.enter_context((OUT/(role+".csv")).open("xb")),
                    stderr=files.enter_context((OUT/(role+".log")).open("xb")))
        try:
            start("gateway","gateway",VLG_METRICS_PORT="18190",VLG_EXPECT_READERS="1",
                  VLG_AUDIT_CSV=str(OUT/"gateway.routed.csv"))
            for role,name,topic in (("nav","fast","/vehicle/gnss/fix"),("other","slow","/vehicle/telemetry/fix")):
                start(role,"listener",VLG_LISTENER=name,VLG_SLOW_MS="0",VLG_FIX_TOPIC=topic,
                      VLG_AUDIT_CSV=str(OUT/(role+".routed.csv")))
            wait_until(lambda:has("gateway","VLG_DDS_MATCHED") and all(has(r,"VLG_LISTENER_STARTED") for r in ("nav","other")),20)
            (OUT/"receiver-ready").touch(exist_ok=False)
            wait_until(lambda:(OUT/"stop-receiver").exists(),100)
            time.sleep(.35)
        finally:
            for p in children.values():
                if p.poll() is None:p.terminate()
            for p in children.values():
                try:p.wait(timeout=6)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=3)
        exits={name:p.returncode for name,p in children.items()}
        save(OUT/"receiver-exits.json",exits)
        if any(exits.values()):raise RuntimeError(f"receiver processes failed: {exits}")


def health():
    with urllib.request.urlopen("http://127.0.0.1:18190/healthz",timeout=2) as response:
        print(response.read().decode())


def docker(*args,timeout=30):
    result=subprocess.run(["docker",*map(str,args)],check=True,text=True,stderr=subprocess.PIPE,
                          stdout=subprocess.PIPE,timeout=timeout)
    return result.stdout.strip()


def host(path):
    if path.exists():raise FileExistsError("choose a fresh evidence directory")
    path.mkdir(parents=True);path=path.resolve();save(path/"routes.json",routes())
    token="vlg-multi-"+uuid.uuid4().hex[:12];net_created=False;created=[]
    def name(role):return token+"-"+role
    def wait(predicate,timeout,label):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if predicate():return
            for role in created:
                if role=="primary" and (path/"fault.json").exists():continue
                if docker("inspect","--format","{{.State.Running}}",name(role))!="true":
                    raise RuntimeError(f"{role} stopped while waiting for {label}")
            time.sleep(.08)
        raise TimeoutError(label)
    def has(role,label):
        p=path/(role+".log")
        return p.is_file() and label in p.read_text(errors="replace").splitlines()
    def start(role):
        docker("run","-d","--name",name(role),"--init","--pull=never","--network",token,"--ip6",addr(role),
               "--cap-drop","ALL","--security-opt","no-new-privileges","--read-only","--shm-size","256m",
               "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
               "--user",f"{os.getuid()}:{os.getgid()}","--mount",f"type=bind,source={path},target=/evidence",
               "vlg:local","python3","tools/multiwire.py","receiver" if role=="gateway" else "sender",*(() if role=="gateway" else (role,)))
        created.append(role)
    try:
        docker("network","create","--internal","--ipv6","--subnet",SUBNET,token);net_created=True
        net=json.loads(docker("network","inspect",token))[0]
        if not net["Internal"] or not net["EnableIPv6"]:raise RuntimeError("network is not isolated IPv6")
        save(path/"network-profile.json",{"internal":net["Internal"],"ipv6":net["EnableIPv6"],"subnet":SUBNET,
                                          "image_id":docker("image","inspect","--format","{{.Id}}","vlg:local")})
        start("gateway");wait(lambda:(path/"receiver-ready").exists(),30,"gateway and two ROS readers")
        start("primary");wait(lambda:has("primary","VLG_ACTIVE_SENDING"),18,"active primary")
        start("backup");start("telemetry")
        wait(lambda:all(has(s,"VLG_ACTIVE_SENDING") for s in ("backup","telemetry")),20,"two other active services")
        def ready():
            state=json.loads(docker("exec",name("gateway"),"python3","tools/multiwire.py","health"))
            snap={r["route"]:(r["state"],r["active_source"]) for r in state["routes"]}
            if snap=={1:("valid",1),2:("valid",10)}:save(path/"before-health.json",state);return True
            return False
        wait(ready,10,"primary and telemetry valid before injection")
        topology={}
        for role in ROLES:
            inspected=json.loads(docker("inspect",name(role)))[0]
            ns=inspected["NetworkSettings"];networks=ns["Networks"]
            topology[role]={"running":inspected["State"]["Running"],"image_id":inspected["Image"],
                            "network_ids":[n["NetworkID"] for n in networks.values()],
                            "ipv6":networks[token]["GlobalIPv6Address"],"sandbox_id":ns["SandboxID"],
                            "port_bindings":inspected["HostConfig"].get("PortBindings") or {}}
        save(path/"container-topology.json",{"network_id":net["Id"],"roles":topology})
        time.sleep(.75)
        fault={"before_docker_kill_ns":NOW(),"primary_running":True}
        docker("kill","--signal","KILL",name("primary"))
        code=int(docker("wait",name("primary")));fault.update(after_docker_wait_ns=NOW(),container_exit=code)
        if code!=137:raise RuntimeError(f"expected killed primary exit 137, got {code}")
        save(path/"fault.json",fault)
        def recovered():
            state=json.loads(docker("exec",name("gateway"),"python3","tools/multiwire.py","health"))
            snap={r["route"]:(r["state"],r["active_source"]) for r in state["routes"]}
            if snap=={1:("degraded_backup",2),2:("valid",10)}:save(path/"after-health.json",state);return True
            return False
        wait(recovered,7,"active backup and uninterrupted second route")
        time.sleep(.7)
        exit_codes={"primary":code}
        for role in ("telemetry","backup"):
            docker("stop","--time","5",name(role));rc=int(docker("wait",name(role)))
            exit_codes[role]=rc
            if rc:raise RuntimeError(f"{role}: exit {rc}")
        (path/"stop-receiver").touch(exist_ok=False)
        exit_codes["gateway"]=int(docker("wait",name("gateway"),timeout=12))
        save(path/"container-exits.json",exit_codes)
        if exit_codes["gateway"]:raise RuntimeError("receiver cleanup failed")
    finally:
        for role in reversed(created):
            try:
                logs=subprocess.run(["docker","logs",name(role)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=5)
                (path/(role+"-container.log")).write_bytes(logs.stdout)
            finally:subprocess.run(["docker","rm","-f",name(role)],check=False,stdout=subprocess.DEVNULL,timeout=10)
        if net_created:docker("network","rm",token)
    from multiwire_report import audit
    result=audit(path);save(path/"multiwire-summary.json",result)
    print(json.dumps(result,indent=2))


def main():
    ap=argparse.ArgumentParser(description=__doc__);subs=ap.add_subparsers(dest="command",required=True)
    subs.add_parser("receiver");subs.add_parser("health")
    subs.add_parser("sender").add_argument("role",choices=("primary","backup","telemetry"))
    subs.add_parser("run").add_argument("out",type=Path)
    a=ap.parse_args()
    if a.command=="sender":sender(a.role)
    elif a.command=="receiver":receiver()
    elif a.command=="health":health()
    else:host(a.out)
if __name__=="__main__":main()
