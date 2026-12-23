#!/usr/bin/env python3
"""Real 2-packet production gateway path: crash the source precisely before its completion record."""
import argparse,csv,json,os,signal,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import ExitStack
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.routed_run import save,topology
from tools.routed_report import rows,compare_senders,audit_routes

def must(ok,msg):
    if not ok:raise RuntimeError(msg)

def replay(out):
    src={(1,1):out/"primary.csv"};ji={(1,1):out/"primary.offers.csv"};gw=out/"gateway.routed.csv"
    normal,unknown=compare_senders(gw,src)
    result,extra=compare_senders(gw,src,ji,{(1,1)})
    c=result["1:1"]
    must(unknown==1 and extra==0 and c["sent"]==1 and c["journaled_attempts"]==2 and c["observed"]==2 and
         c["attempts_without_confirmation"]==1 and c["observed_without_sender_confirmation"]==1,"not the intended crash boundary")
    audit=audit_routes(gw,{"fast":out/"listener.routed.csv"},{1:200})
    must(not audit["errors"],audit["errors"])
    must([(r["origin_seq"],r["outcome"]) for r in rows(out/"listener.routed.csv") if r["kind"]=="use"]==[(0,"accepted"),(1,"accepted")],
         "consumer did not use both frames")
    return {"without_offer_journal_unmatched":unknown,"with_offer_journal":c,"audited_consumer_uses":2}

def run(bins,out):
    out.mkdir(parents=True,exist_ok=False);cfg=topology(out,"kill","single")
    wire=json.loads((out/"someip.json").read_text());port=33750
    wire["network"]="vlg-inflight-"+str(os.getpid());wire["routing"]["host"]["port"]=str(port)
    wire["routing"]["guests"]["ports"]=[{"first":str(port+2),"last":str(port+100)}];save(out/"someip.json",wire)
    base={**os.environ,"RMW_IMPLEMENTATION":"rmw_fastrtps_cpp","FASTRTPS_DEFAULT_PROFILES_FILE":str(ROOT/"deploy/fastdds-shm.xml"),
          "VLG_ROUTES":str(out/"routes.json"),"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_EXPECT_READERS":"1",
          "VLG_STRICT_AUDIT":"1","VLG_USE_GUARD":"on","VLG_LISTENER":"fast","VLG_SLOW_MS":"0","VLG_FIX_TOPIC":cfg["routes"][0]["egress"]["fix_topic"]}
    with ExitStack() as stack:
        kids=[]
        def start(exe,name,**opts):
            p=subprocess.Popen([str(exe)],env={**base,**opts},stdout=stack.enter_context((out/(name+".csv")).open("x")),
                        stderr=stack.enter_context((out/(name+".log")).open("x")));kids.append(p);return p
        def stop():
            for p in reversed(kids):
                if p.poll() is None:p.terminate()
            for p in kids:
                try:p.wait(timeout=3)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=2)
        stack.callback(stop)
        def wait(fn,label):
            by=time.monotonic()+10
            while not fn():
                if time.monotonic()>by or any(p.poll() is not None for p in kids):raise RuntimeError("did not reach "+label)
                time.sleep(.005)
        def marker(name,s):wait(lambda:s in (out/(name+".log")).read_text(errors="replace"),s)
        exe=bins/"transport/vlg_local_router";router=start(exe if exe.exists() else bins/"vlg_local_router","router")
        marker("router","VLG_ROUTER_STARTED")
        gateway=start(bins/"vlg_gateway","gateway",VLG_AUDIT_CSV=str(out/"gateway.routed.csv"))
        listener=start(bins/"vlg_listener","listener",VLG_AUDIT_CSV=str(out/"listener.routed.csv"));marker("gateway","VLG_DDS_MATCHED")
        primary=start(bins/"vlg_inflight_provider_probe","primary",VLG_OFFER_JOURNAL=str(out/"primary.offers.csv"))
        marker("primary","VLG_AFTER_PUBLISH_BEFORE_CONFIRM")
        def used():
            return any(r["kind"]=="use" and r["origin_seq"]==1 and r["outcome"]=="accepted" for r in rows(out/"listener.routed.csv"))
        wait(used,"second accepted DDS use");primary.kill();must(primary.wait(timeout=2)==-signal.SIGKILL,"not SIGKILL")
        for p in (gateway,listener,router):p.terminate();must(p.wait(timeout=4)==0,"bad teardown")
    result=replay(out);save(out/"summary.json",result);print(json.dumps(result))

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("bin_dir",type=Path);ap.add_argument("--out",type=Path);a=ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="vlg-inflight-") as t:run(a.bin_dir.resolve(),a.out.resolve() if a.out else Path(t)/"capture")
