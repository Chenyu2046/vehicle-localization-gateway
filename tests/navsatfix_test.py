#!/usr/bin/env python3
"""A genuine rclpy subscriber exercises vlg_gateway and two separate synthetic providers."""
import csv, json, math, os, signal, subprocess, sys, tempfile, time
from contextlib import ExitStack
from pathlib import Path
import rclpy
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
from sensor_msgs.msg import NavSatFix, NavSatStatus
from std_msgs.msg import String
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.routed_run import save,topology

def check(bindir):
    with tempfile.TemporaryDirectory(prefix="vlg-nav-") as tmp, ExitStack() as stack:
        out=Path(tmp); spec=topology(out,"kill","dual")
        egress=spec["routes"][0]["egress"];egress.update(fix_type="navsatfix",audit_topic="/vlg/fix")
        save(out/"routes.json",spec)
        env={**os.environ,"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_ROUTES":str(out/"routes.json"),
             "VLG_MODE":"gate","VLG_EXPECT_READERS":"3","VLG_EXPECT_HEALTH_READERS":"1","VLG_RATE":"10",
             "VLG_ACTIVE_AFTER":"2","VLG_COUNT":"0","VLG_PHASE":"live","VLG_SIM_DELIVERY_DELAY_MS":"80"}
        children=[]
        def start(name,exe,**overrides):
            log=stack.enter_context((out/(name+".log")).open("w"))
            p=subprocess.Popen([str(exe)],env={**env,**overrides},stdout=stack.enter_context((out/(name+".csv")).open("w")),stderr=log)
            children.append(p)
            return p
        def cleanup():
            for p in reversed(children):
                if p.poll() is None:p.terminate()
            for p in children:
                try:p.wait(timeout=4)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=2)
        stack.callback(cleanup)
        router=bindir/"transport/vlg_local_router"
        if not router.is_file():router=bindir/"vlg_local_router"
        start("router",router)
        rclpy.init();stack.callback(rclpy.shutdown)
        node=rclpy.create_node("vlg_real_navsatfix_consumer");stack.callback(node.destroy_node)
        fixes=[];audit=[];health=[]
        volatile=QoSProfile(depth=16,reliability=ReliabilityPolicy.BEST_EFFORT,durability=DurabilityPolicy.VOLATILE)
        retained=QoSProfile(depth=1,reliability=ReliabilityPolicy.RELIABLE,durability=DurabilityPolicy.TRANSIENT_LOCAL)
        node.create_subscription(NavSatFix,egress["fix_topic"],lambda m:fixes.append((m,time.time_ns(),time.monotonic_ns())),volatile)
        node.create_subscription(String,"/vlg/fix",lambda m:audit.append(m.data),volatile)
        node.create_subscription(String,egress["health_topic"],lambda m:health.append(m.data),retained)
        def until(fn,reason):
            end=time.monotonic()+12
            while not fn():
                if time.monotonic()>=end:
                    raise RuntimeError(reason+"; "+str({p.name:p.read_text(errors="replace")[-350:] for p in out.glob("*.log")}))
                rclpy.spin_once(node,timeout_sec=.025)
        until(lambda:"VLG_ROUTER_STARTED" in (out/"router.log").read_text(),"router not ready")
        typed=dict(VLG_INPUT_TYPE="navsatfix",VLG_FIX_TOPIC=egress["fix_topic"],VLG_STRICT_AUDIT="1")
        fast=start("typed-fast",bindir/"vlg_listener",VLG_LISTENER="fast",**typed)
        slow=start("typed-slow",bindir/"vlg_listener",VLG_LISTENER="slow",VLG_SLOW_MS="230",**typed)
        start("gateway",bindir/"vlg_gateway")
        until(lambda: any(s.startswith("waiting ") for s in health) and "VLG_DDS_MATCHED" in (out/"gateway.log").read_text(),"not matched")
        primary=start("primary",bindir/"vlg_provider",VLG_SOURCE_ID="1",VLG_ORIGIN_EPOCH="8",VLG_APP_NAME="vlg-primary")
        until(lambda:sum(x.startswith("VLG2 1 1 8 ") for x in audit)>=3,"no primary audit")
        backup=start("backup",bindir/"vlg_provider",VLG_SOURCE_ID="2",VLG_ORIGIN_EPOCH="1",VLG_APP_NAME="vlg-backup")
        until(lambda:"VLG_ACTIVE_SENDING" in (out/"backup.log").read_text(),"backup not live")
        primary.send_signal(signal.SIGKILL);primary.wait(timeout=3)
        until(lambda:any(s.startswith("degraded_backup ") and "active_source=2" in s for s in health) and
              sum(x.startswith("VLG2 1 2 1 ") for x in audit)>=4 and len(fixes)>=6,"backup not observed")
        assert primary.returncode==-signal.SIGKILL and backup.poll() is None
        assert all("route=1" in s and "reason=" in s for s in health)
        captures=[(int(x.split()[2]),int(x.split()[7])) for x in audit]
        matched={1:0,2:0};ages=[];errors=[]
        for fix,wall,mono in fixes:
            assert fix.header.frame_id=="gnss_antenna"
            assert fix.status.status==NavSatStatus.STATUS_FIX and fix.status.service==NavSatStatus.SERVICE_GPS
            assert fix.latitude==30.573095 and fix.longitude==104.066443 and math.isnan(fix.altitude)
            assert fix.position_covariance_type==NavSatFix.COVARIANCE_TYPE_UNKNOWN
            stamp=fix.header.stamp.sec*10**9+fix.header.stamp.nanosec
            # Pair separate DDS topics by original timestamp. Best effort allows
            # a small unmatched boundary, but require multiple matches per source.
            nearest=min(captures,key=lambda v:abs(stamp-(v[1]+wall-mono)))
            error=abs(stamp-(nearest[1]+wall-mono))
            if error<3_000_000:
                matched[nearest[0]]+=1;errors.append(error)
                assert wall-stamp>=70_000_000 # truly held after acquisition for 80ms
                ages.append(wall-stamp)
        assert min(matched.values())>=2,matched
        fast.terminate();slow.terminate()
        assert fast.wait(timeout=4)==0 and slow.wait(timeout=4)==0
        def native(label):
            with (out/("typed-"+label+".csv")).open() as stream:
                return [r for r in csv.DictReader(stream) if r["kind"]=="use"]
        native_fast,native_slow=native("fast"),native("slow")
        assert len(native_fast)>=3 and all(r["decision"]=="accepted" for r in native_fast),native_fast
        assert native_slow and all(r["decision"]=="expired" for r in native_slow),native_slow
        result={"native_fast_accepted":len(native_fast),"native_slow_expired":len(native_slow),"fixes":len(fixes),"VLG2_records":len(audit),"matched":matched,
                "min_capture_age_ms":min(ages)/1e6,"max_stamp_error_ms":max(errors)/1e6,
                "health":health,"primary_exit":primary.returncode}
        if os.getenv("VLG_NAV_TEST_REPORT"):save(Path(os.environ["VLG_NAV_TEST_REPORT"]),result)
        print(json.dumps(result))
if __name__=="__main__":check(Path(sys.argv[1]).resolve())
