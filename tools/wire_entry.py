#!/usr/bin/env python3
"""Configure the interface scope, then exec the actual gateway/provider (not a test sender)."""
import hashlib
import json
import os
import socket
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def render(template,index):
    profile=json.loads(template)
    scope=profile["service-discovery"]["multicast"]
    if scope!="ff02::114%@INDEX@" or index<=0:raise ValueError("unexpected scoped multicast template")
    profile["service-discovery"]["multicast"]=scope.replace("@INDEX@",str(index))
    return json.dumps(profile,indent=2)+"\n"


def main(role):
    if role not in ("gnss-gateway","gnss-first","gnss-second"):raise ValueError("unknown wire role")
    gateway=role=="gnss-gateway"
    template=Path("/gateway.in" if gateway else "/provider.in")
    profile=Path("/tmp/vlg-wire.json")
    profile.write_text(render(template.read_text(),socket.if_nametoindex("eth0")))
    env=dict(os.environ,VSOMEIP_CONFIGURATION=str(profile))
    exe=ROOT/"build"/("vlg_gateway" if gateway else "vlg_provider")
    if not gateway:
        env.update(VLG_SUBSCRIPTION_MODE="remote",VLG_ECHO_CLIENT=str(0x4501),
                   VLG_PHASE="phase1" if role=="gnss-first" else "phase2",VLG_HOLD_FOR_KILL="0",
                   VLG_REPLAY_FILE="/evidence/replay.vlg")
        print(f"VLG_PRODUCTION_SENDER sha256={hashlib.sha256(exe.read_bytes()).hexdigest()}",file=sys.stderr,flush=True)
    os.execve(str(exe),[str(exe)],env)
if __name__=="__main__":main(sys.argv[1])
