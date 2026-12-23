#!/usr/bin/env python3
"""Long-running same-host HA test with a single uninterrupted gateway and actual process faults."""
import argparse,csv,json,os,shutil,signal,time
from contextlib import ExitStack
from pathlib import Path
if __package__:
    from . import metrics_audit
    from .routed_run import topology,save
    from .run import Child,ROOT,NOW
else:
    import metrics_audit
    from routed_run import topology,save
    from run import Child,ROOT,NOW

def run(a):
    out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
    if shutil.disk_usage(out).free < 100*1024**2+a.seconds*65*700:raise RuntimeError("not enough disk headroom for raw events")
    cfg=topology(out,"kill","dual");wire=json.loads((out/"someip.json").read_text())
    wire["network"]="vlg-soak-"+str(os.getpid())
    wire["routing"]["host"]["port"]=str(a.router_port)
    wire["routing"]["guests"]["ports"]=[{"first":str(a.router_port+2),"last":str(a.router_port+100)}]
    save(out/"someip.json",wire);port=metrics_audit.free_port()
    base={**os.environ,"ROS_DOMAIN_ID":str(a.domain),"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_ROUTES":str(out/"routes.json"),
          "VLG_STRICT_AUDIT":"1","VLG_SUBSCRIPTION_MODE":"local","VLG_MODE":"gate","VLG_PHASE":"live","VLG_COUNT":"0",
          "VLG_EXPECT_READERS":"1","VLG_ACTIVE_AFTER":"5","VLG_LISTENER":"fast","VLG_SLOW_MS":"0","VLG_USE_GUARD":"on",
          "VLG_FIX_TOPIC":cfg["routes"][0]["egress"]["fix_topic"],"RMW_IMPLEMENTATION":"rmw_fastrtps_cpp",
          "ROS_LOG_DIR":str(out/"ros_logs"),"FASTRTPS_DEFAULT_PROFILES_FILE":str(ROOT/"deploy/fastdds-shm.xml")}
    base.pop("ROS_LOCALHOST_ONLY",None)
    router=a.bin_dir/"transport"/"vlg_local_router"
    if not router.exists():router=a.bin_dir/"vlg_local_router"
    import hashlib
    bins={s:(a.bin_dir/("vlg_"+s)).resolve(strict=True) for s in ("provider","gateway","listener")}
    bins["router"]=router.resolve(strict=True)
    m={"schema":2,"complete":False,"primary_offer_journals":True,"duration_s":a.seconds,"planned_faults":a.faults,"primary_hz":50,"backup_hz":10,
       "faults":[],"clock":"same-host CLOCK_MONOTONIC","binary_sha256":{s:hashlib.sha256(p.read_bytes()).hexdigest() for s,p in bins.items()},
       "cpu_affinity":sorted(os.sched_getaffinity(0)),"scope":"synthetic sources; real local vSomeIP and Fast DDS; one gateway process"}
    save(out/"manifest.json",m);children=[];ending=set()
    with ExitStack() as stack:
        def start(role,binary,**env):
            p=Child(role,bins[binary],{**base,**env},out,stack);children.append(p);return p
        def check():
            for p in children:
                code=p.poll()
                if code is not None and (p.role not in ending or code!=p.expected_exit):raise RuntimeError(f"{p.role} unexpected exit {code}")
        def wait(predicate,seconds):
            end=time.monotonic()+seconds
            while True:
                check()
                if predicate():return
                if time.monotonic()>=end:raise TimeoutError("stage readiness or fault recovery timed out")
                time.sleep(.025)
        def marker(p,s):wait(lambda:s in p.stderr.read_text(errors="replace"),12)
        def healthy(source):
            h=json.loads(metrics_audit.get(port,"/healthz"))["routes"][0]
            return h["active_source"]==source and h["state"]==("valid" if source==1 else "degraded_backup")
        def signal_at(p,sig):
            if sig in (signal.SIGKILL,signal.SIGTERM):ending.add(p.role)
            if sig==signal.SIGKILL:p.expected_exit=-int(sig)
            at=NOW()
            if not p.signal_if_running(sig):raise RuntimeError(f"cannot signal {p.role}")
            return at
        def stop(p):
            if p.poll() is None:signal_at(p,signal.SIGTERM)
            wait(lambda:p.poll() is not None,5)
        def source(epoch):
            return start("primary-"+str(epoch),"provider",VLG_RATE="50",VLG_SOURCE_ID="1",VLG_ORIGIN_EPOCH=str(epoch),VLG_APP_NAME="vlg-primary",
                         VLG_OFFER_JOURNAL=str(out/("primary-"+str(epoch)+".offers.csv")))
        scraper=metrics_audit.Scraper(out,port,1)
        try:
            rt=start("router","router");marker(rt,"VLG_ROUTER_STARTED")
            gw=start("gateway","gateway",VLG_METRICS_PORT=str(port),VLG_AUDIT_CSV=str(out/"gateway.routed.csv"))
            li=start("listener","listener",VLG_AUDIT_CSV=str(out/"listener.routed.csv"))
            marker(gw,"VLG_DDS_MATCHED");epoch=8;primary=source(epoch);marker(primary,"VLG_ACTIVE_SENDING")
            backup=start("backup","provider",VLG_RATE="10",VLG_SOURCE_ID="2",VLG_ORIGIN_EPOCH="1",VLG_APP_NAME="vlg-backup")
            marker(backup,"VLG_ACTIVE_SENDING");wait(lambda:healthy(1),5);scraper.start()
            m.update(gateway_pid=gw.pid,observation_start_ns=NOW());save(out/"manifest.json",m)
            start_ns=m["observation_start_ns"];finish=start_ns+int(a.seconds*1e9)
            instants=[start_ns+int(a.seconds*(i+1)/(a.faults+1)*1e9) for i in range(a.faults)]
            alive=stack.enter_context((out/"liveness.csv").open("x",newline=""));writer=csv.writer(alive)
            writer.writerow(("monotonic_ns","gateway_pid","active_source","state","rss_kib","disk_free_bytes"))
            next_sample=start_ns
            while NOW()<finish:
                check()
                i=len(m["faults"])
                if i<len(instants) and NOW()>=instants[i]:
                    action="kill_restart" if i%2==0 else "suspend_resume";evt={"case":action,"primary_before":primary.pid}
                    evt["fault_ns"]=signal_at(primary,signal.SIGKILL if action=="kill_restart" else signal.SIGSTOP)
                    wait(lambda:healthy(2),5);evt["backup_health_seen_ns"]=NOW()
                    time.sleep(1.2);evt["recovery_start_ns"]=NOW()
                    if action=="kill_restart":
                        wait(lambda:primary.poll() is not None,2);epoch+=1;primary=source(epoch);marker(primary,"VLG_ACTIVE_SENDING")
                    else:signal_at(primary,signal.SIGCONT)
                    wait(lambda:healthy(1),8);evt.update(primary_after=primary.pid,primary_health_seen_ns=NOW())
                    m["faults"].append(evt);save(out/"manifest.json",m)
                if NOW()>=next_sample:
                    free=shutil.disk_usage(out).free
                    if free<90*1024**2:raise RuntimeError("aborting before exhausting evidence disk")
                    h=json.loads(metrics_audit.get(port,"/healthz"))["routes"][0]
                    rss=next(x.split()[1] for x in Path(f"/proc/{gw.pid}/status").read_text().splitlines() if x.startswith("VmRSS:"))
                    writer.writerow((NOW(),gw.pid,h["active_source"],h["state"],rss,free));alive.flush()
                    next_sample=NOW()+5_000_000_000
                time.sleep(.05)
            m["observation_end_ns"]=NOW()
            for p in (primary,backup):stop(p)
            time.sleep(.3);scraper.snapshot();stop(gw);stop(li);stop(rt)
            m["resources"]={p.role:p.rusage for p in children};m["complete"]=True
        except Exception as exc:
            m["error"]=str(exc);raise
        finally:
            scraper.stop()
            for p in reversed(children):
                if p.poll() is None:p.signal_if_running(signal.SIGCONT);p.signal_if_running(signal.SIGTERM)
            end=time.monotonic()+4
            for p in children:
                while p.poll() is None and time.monotonic()<end:time.sleep(.02)
                if p.poll() is None:
                    p.signal_if_running(signal.SIGKILL)
                    while p.poll() is None:time.sleep(.02)
            save(out/"manifest.json",m)
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--bin-dir",type=Path,default=Path("build"))
    p.add_argument("--out",type=Path,required=True);p.add_argument("--seconds",type=int,default=3600)
    p.add_argument("--faults",type=int,default=4);p.add_argument("--domain",type=int,default=95)
    p.add_argument("--router-port",type=int,default=32350)
    a=p.parse_args()
    if not(10<=a.seconds<=10800 and 1<=a.faults<=20 and a.seconds/(a.faults+1)>=4 and 0<=a.domain<=100 and 1025<a.router_port<65000):
        p.error("out of range or fault intervals overlap")
    out=run(a)
    if __package__:from .soak_report import verify
    else:from soak_report import verify
    result=verify(out);save(out/"summary.json",result);print(json.dumps(result))
if __name__=="__main__":main()
