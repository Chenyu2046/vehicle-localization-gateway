#!/usr/bin/env python3
"""Observe the same ~500 m backup offset with the configurable guard off vs on."""
import argparse,csv,json,os,signal,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import ExitStack
import rclpy
from rclpy.qos import QoSProfile,ReliabilityPolicy,DurabilityPolicy
from sensor_msgs.msg import NavSatFix
from std_msgs.msg import String
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.routed_run import save,topology
from tools.routed_report import rows,identity

def check(x,message):
    if not x:raise ValueError(message)

def analyze(out):
    enabled=json.loads((out/"routes.json").read_text())["routes"][0]["failover"]["position_check_enabled"]
    fault=json.loads((out/"fault.json").read_text());g=list(rows(out/"gateway.routed.csv"))
    by_id={};rejected=[];accepted=0
    for r in g:
        if r["kind"]=="receive" and r["outcome"]=="accepted":by_id[identity(r)]=by_id.get(identity(r),0)+1;accepted+=1
        elif r["kind"]=="terminal":
            k=identity(r);check(by_id.get(k,0)>0,"missing acceptance");by_id[k]-=1
            if r["outcome"]=="position_inconsistent":rejected.append(r)
    check(accepted and not any(by_id.values()),"unaccounted accepted identities")
    with (out/"observed-fixes.csv").open() as f:fixes=list(csv.DictReader(f))
    with (out/"observed-health.csv").open() as f:health=list(csv.DictReader(f))
    far=[x for x in fixes if abs(float(x["latitude"])-30.577595)<1e-7]
    near_after=[x for x in fixes if int(x["at_ns"])>fault["return_near_ns"] and abs(float(x["latitude"])-30.573095)<1e-7]
    check(any(int(x["at_ns"])<fault["kill_ns"] for x in fixes) and near_after,"missing pre-fault primary or recovered near fix")
    if enabled:
        check(not far and rejected,"guard leaked far fix or never witnessed a rejection")
        check(any("reason=position_inconsistent" in x["state"] for x in health),"missing degraded health reason")
    else:check(far and not rejected,"disabled control did not deliver far fix")
    check(any(r["kind"]=="terminal" and r["source"]==2 and r["outcome"]=="forwarded" and r["captured_ns"]>=fault["return_near_ns"] for r in g),"no fresh plausible backup was actually forwarded")
    return {"guard":enabled,"accepted":accepted,"observed_navsatfix":len(fixes),"far_fixes_observed":len(far),
            "position_inconsistent":len(rejected),"near_fixes_after_restore":len(near_after),"unaccounted_outcomes":0}

def run(bins,out,enabled):
    out.mkdir(parents=True,exist_ok=False);cfg=topology(out,"kill","dual");route=cfg["routes"][0]
    route["failover"]["position_check_enabled"]=enabled;route["egress"].update(fix_type="navsatfix",audit_topic="");save(out/"routes.json",cfg)
    wire=json.loads((out/"someip.json").read_text());port=34150
    wire["network"]="vlg-pos-"+str(os.getpid());wire["routing"]["host"]["port"]=str(port)
    wire["routing"]["guests"]["ports"]=[{"first":str(port+2),"last":str(port+100)}];save(out/"someip.json",wire)
    base={**os.environ,"VLG_ROUTES":str(out/"routes.json"),"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_STRICT_AUDIT":"1",
          "VLG_ACTIVE_AFTER":"4","VLG_PHASE":"live","VLG_RATE":"50","VLG_COUNT":"0","VLG_EXPECT_READERS":"1",
          "VLG_EXPECT_HEALTH_READERS":"1","VLG_TEST_NEAR_FILE":str(out/"near.request")}
    with ExitStack() as stack:
        children=[]
        def launch(name,path,**opts):
            p=subprocess.Popen([str(path)],env={**base,**opts},stdout=stack.enter_context((out/(name+".csv")).open("x")),
                          stderr=stack.enter_context((out/(name+".log")).open("x")));children.append(p);return p
        def end():
            for p in reversed(children):
                if p.poll() is None:p.terminate()
            for p in children:
                try:p.wait(timeout=3)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=2)
        stack.callback(end)
        rclpy.init();stack.callback(rclpy.shutdown);node=rclpy.create_node("vlg_position_witness");stack.callback(node.destroy_node)
        fixes=[];health=[]
        def fix(m):fixes.append((time.monotonic_ns(),m.latitude,m.longitude,m.header.stamp.sec,m.header.stamp.nanosec))
        node.create_subscription(NavSatFix,route["egress"]["fix_topic"],fix,QoSProfile(depth=32,reliability=ReliabilityPolicy.BEST_EFFORT))
        node.create_subscription(String,route["egress"]["health_topic"],lambda m:health.append((time.monotonic_ns(),m.data)),
                  QoSProfile(depth=8,reliability=ReliabilityPolicy.RELIABLE,durability=DurabilityPolicy.TRANSIENT_LOCAL))
        def wait(fn,msg):
            by=time.monotonic()+8
            while not fn():
                if time.monotonic()>by:raise TimeoutError(msg)
                rclpy.spin_once(node,timeout_sec=.015)
        def marker(name,word):wait(lambda:word in (out/(name+".log")).read_text(errors="replace"),word)
        exe=bins/"transport/vlg_local_router";router=launch("router",exe if exe.exists() else bins/"vlg_local_router");marker("router","VLG_ROUTER_STARTED")
        gw=launch("gateway",bins/"vlg_gateway",VLG_AUDIT_CSV=str(out/"gateway.routed.csv"));marker("gateway","VLG_DDS_MATCHED")
        p=launch("primary",bins/"vlg_provider",VLG_APP_NAME="vlg-primary",VLG_SOURCE_ID="1",VLG_ORIGIN_EPOCH="8",VLG_OFFER_JOURNAL=str(out/"primary.offers.csv"))
        marker("primary","VLG_ACTIVE_SENDING");wait(lambda:len(fixes)>=3,"missing initial NavSatFix")
        b=launch("backup",bins/"vlg_position_provider_probe");marker("backup","VLG_TEST_BACKUP_READY")
        killed=time.monotonic_ns();p.kill();check(p.wait(timeout=3)==-signal.SIGKILL,"no SIGKILL")
        if enabled:wait(lambda:any("reason=position_inconsistent" in x[1] for x in health),"missing rejection witness")
        else:wait(lambda:any(abs(x[1]-30.577595)<1e-7 for x in fixes),"missing positive control")
        near=time.monotonic_ns();(out/"near.request").touch();save(out/"fault.json",{"kill_ns":killed,"return_near_ns":near})
        wait(lambda:sum(x[0]>near and abs(x[1]-30.573095)<1e-7 for x in fixes)>=3,"no plausible backup recovery")
        for proc in (b,gw,router):proc.terminate();check(proc.wait(timeout=4)==0,"unclean child exit")
        for name,header,data in (("observed-fixes.csv",("at_ns","latitude","longitude","stamp_sec","stamp_ns"),fixes),("observed-health.csv",("at_ns","state"),health)):
            with (out/name).open("x",newline="") as o:w=csv.writer(o);w.writerow(header);w.writerows(data)
    r=analyze(out);save(out/"summary.json",r);print(json.dumps(r))

if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("bin_dir",type=Path);a.add_argument("--out",type=Path);x=a.parse_args()
    with tempfile.TemporaryDirectory(prefix="vlg-position-") as t:
        base=(x.out or Path(t)).resolve()
        for arm in (False,True):run(x.bin_dir.resolve(),base/("on" if arm else "off"),arm)
