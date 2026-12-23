#!/usr/bin/env python3
"""Real data path with a test-only scheduler latch. Preserve raw evidence with --out."""
import argparse,json,os,signal,subprocess,sys,tempfile,time
from contextlib import ExitStack
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.routed_run import save,topology
from tools.routed_report import rows,identity,audit_routes,compare_senders

def checked(ok,msg):
    if not ok:raise ValueError(msg)

def replay(out):
    gt=list(rows(out/"gateway.routed.csv"));ll=list(rows(out/"listener.routed.csv"))
    result=audit_routes(out/"gateway.routed.csv",{"fast":out/"listener.routed.csv"},{1:200})
    checked(not result["errors"],result["errors"])
    coverage,unknown=compare_senders(out/"gateway.routed.csv",{(1,1):out/"primary.csv",(1,2):out/"backup.csv"},{(1,1):out/"primary.offers.csv"},{(1,1)})
    checked(not unknown,"receive without real sender")
    sw=[r for r in gt if r["kind"]=="transition" and r["previous_source"]==1 and r["active_source"]==2]
    checked(len(sw)==1,"zero/multiple handoffs")
    at=sw[0]["at_ns"];killed=json.loads((out/"fault.json").read_text())["kill_ns"]
    checked(at>=killed,"handoff predates injected kill")
    retired=[r for r in gt if r["kind"]=="terminal" and r["at_ns"]==at and r["source"]==1
             and r["outcome"] in ("expired_in_queue","standby_discarded")]
    checked(retired,"no admitted pending primary item retired at switch")
    before={identity(r) for r in gt if r["kind"]=="receive" and r["outcome"]=="accepted" and r["at_ns"]<at}
    checked(all(identity(r) in before for r in retired),"retired slot was not admitted before handoff")
    checked(not any(r["kind"]=="terminal" and r["source"]==1 and r["outcome"]=="forwarded" and r["at_ns"]>=at for r in gt),
            "retired source forwarded after switch")
    uses=[r for r in ll if r["kind"]=="use" and r["outcome"]=="accepted"]
    checked(any(r["source"]==1 and r["at_ns"]<killed for r in uses),"no prior primary use")
    bu=next((r for r in uses if r["source"]==2 and r["at_ns"]>=at),None)
    checked(bu is not None,"no accepted backup at consumer")
    return {"retired_inputs":[identity(r) for r in retired],"retired_outcomes":[r["outcome"] for r in retired],
            "source_coverage":coverage,"accepted_backup_after_kill_ms":(bu["at_ns"]-killed)/1e6,
            "no_retired_source_forwarded":True,"scope":"production engine and adapters, test-only scheduler pause; synthetic sources"}

def run(bins,out,mode):
    out.mkdir(parents=True,exist_ok=False);cfg=topology(out,"kill","dual");cfg["scheduler"]["mode"]=mode;save(out/"routes.json",cfg)
    wire=json.loads((out/"someip.json").read_text());port=33050
    wire["network"]="vlg-pending-"+str(os.getpid());wire["routing"]["host"]["port"]=str(port)
    wire["routing"]["guests"]["ports"]=[{"first":str(port+2),"last":str(port+100)}];save(out/"someip.json",wire)
    base={**os.environ,"RMW_IMPLEMENTATION":"rmw_fastrtps_cpp","FASTRTPS_DEFAULT_PROFILES_FILE":str(ROOT/"deploy/fastdds-shm.xml"),"VLG_ROUTES":str(out/"routes.json"),"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_STRICT_AUDIT":"1",
          "VLG_PHASE":"live","VLG_RATE":"50","VLG_ACTIVE_AFTER":"8","VLG_COUNT":"0","VLG_USE_GUARD":"on","VLG_LISTENER":"fast","VLG_SLOW_MS":"0",
          "VLG_TEST_HOLD_FILE":str(out/"hold.request"),"VLG_FIX_TOPIC":cfg["routes"][0]["egress"]["fix_topic"]}
    with ExitStack() as stack:
        kids={}
        def start(role,exe,**kw):
            p=subprocess.Popen([str(exe)],env={**base,**kw},stdout=stack.enter_context((out/(role+".csv")).open("x")),
                               stderr=stack.enter_context((out/(role+".log")).open("x")))
            kids[role]=p;return p
        def end():
            for p in reversed(list(kids.values())):
                if p.poll() is None:p.terminate()
            for p in kids.values():
                try:p.wait(timeout=3)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=2)
        stack.callback(end)
        def marker(role,word):
            t=time.monotonic()+10
            while word not in (out/(role+".log")).read_text(errors="replace"):
                if kids[role].poll() is not None or time.monotonic()>t:raise RuntimeError(f"missing {role}/{word}")
                time.sleep(.006)
        router=bins/"transport/vlg_local_router"
        start("router",router if router.exists() else bins/"vlg_local_router");marker("router","VLG_ROUTER_STARTED")
        gw=start("gateway",bins/"vlg_pending_slot_probe",VLG_AUDIT_CSV=str(out/"gateway.routed.csv"))
        listener=start("listener",bins/"vlg_listener",VLG_AUDIT_CSV=str(out/"listener.routed.csv"));marker("gateway","VLG_DDS_MATCHED")
        primary=start("primary",bins/"vlg_provider",VLG_SOURCE_ID="1",VLG_OFFER_JOURNAL=str(out/"primary.offers.csv"),VLG_ORIGIN_EPOCH="8",VLG_APP_NAME="vlg-primary")
        marker("primary","VLG_ACTIVE_SENDING")
        backup=start("backup",bins/"vlg_provider",VLG_SOURCE_ID="2",VLG_ORIGIN_EPOCH="1",VLG_APP_NAME="vlg-backup")
        marker("backup","VLG_ACTIVE_SENDING");(out/"hold.request").touch();marker("gateway","VLG_SLOT_PENDING")
        killed=time.monotonic_ns();primary.kill();checked(primary.wait(timeout=2)==-signal.SIGKILL,"primary kill did not terminate")
        save(out/"fault.json",{"kill_ns":killed,"mode":mode});marker("gateway","VLG_SLOT_RETIRED");marker("gateway","VLG_BACKUP_FORWARDED")
        time.sleep(.15)
        for p in (backup,gw,listener,kids["router"]):
            p.terminate();checked(p.wait(timeout=4)==0,"non-clean shutdown")
    r=replay(out);save(out/"summary.json",r);return r

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("bin_dir",type=Path);p.add_argument("--out",type=Path);a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="vlg-pending-") as tmp:
        root=(a.out or Path(tmp)).resolve()
        for mode in ("shared_fifo","per_route_isolated"):print(json.dumps(run(a.bin_dir.resolve(),root/mode,mode)))
if __name__=="__main__":main()
