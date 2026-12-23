#!/usr/bin/env python3
"""Reproducible, local process-level experiments. A synthetic publisher is NOT a GNSS receiver."""
import argparse
import csv
import hashlib
import json
import os
import signal
import time
from contextlib import ExitStack
from pathlib import Path

if __package__:
    from .report import audit_routes
    from .routed_report import rows, percentile, compare_senders
    from .run import Child, ROOT, NOW
else:
    from report import audit_routes
    from routed_report import rows, percentile, compare_senders
    from run import Child, ROOT, NOW


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def topology(path, experiment, policy, tick=2):
    spec=json.loads((ROOT/"deploy/routes.example.json").read_text())
    spec["scheduler"]["tick_ms"]=tick
    if experiment != "neighbor": spec["routes"]=spec["routes"][:1]
    main=spec["routes"][0]
    main["egress"].update(fix_type="vlg2_string",audit_topic="")
    if policy=="single" or experiment=="neighbor":
        main["sources"]=main["sources"][:1]
        main["failover"]={"enabled":False}
    if policy=="immediate":
        main["failover"].update(recover_min_frames=1,recover_window_ms=0,backup_min_hold_ms=0)
    if experiment=="neighbor": spec["scheduler"]["mode"]=policy
    save(path/"routes.json",spec)
    config=json.loads((ROOT/"transport/config/local.json").read_text())
    config["network"]="vlg-routed-local"
    # A dedicated routing manager must survive the simulated primary's SIGKILL.
    config["routing"]["host"]["name"]="vlg-router"

    config["applications"]=[dict(name=n,id=hex(0x4501+i),threads="2",max_dispatchers="0") for i,n in
                            enumerate(("vlg-gateway","vlg-primary","vlg-backup","vlg-telemetry","vlg-router"))]
    config["services"]=[]
    for r in spec["routes"]:
        for src in r["sources"]:
            s=src["someip"];event=hex(s["event"])
            config["services"].append(dict(service=hex(s["service"]),instance=hex(s["instance"]),
                events=[dict(event=event,is_reliable="true",is_field="false")],
                eventgroups=[dict(eventgroup=hex(s["eventgroup"]),events=[event])]))
    save(path/"someip.json",config)
    return spec


def run(args):
    if __package__:from . import metrics_audit as exporter
    else:import metrics_audit as exporter
    out=args.out.resolve();out.mkdir(parents=True,exist_ok=False)
    spec=topology(out,args.experiment,args.policy,args.tick)
    bins={name:(args.bin_dir/("vlg_"+name)).resolve(strict=True) for name in ("provider","listener","gateway")}
    router=args.bin_dir/"vlg_local_router"
    if not router.exists():router=args.bin_dir/"transport"/"vlg_local_router"
    bins["router"]=router.resolve(strict=True)
    env={**os.environ,"VSOMEIP_CONFIGURATION":str(out/"someip.json"),"VLG_ROUTES":str(out/"routes.json"),
         "VLG_MODE":"gate","VLG_PHASE":"live","VLG_COUNT":"0","VLG_EXPECT_READERS":"1",
         "VLG_ACTIVE_AFTER":"10","VLG_STRICT_AUDIT":"1","VLG_DEADLINE_MS":"200","VLG_USE_GUARD":"on",
         "VLG_LISTENER":"fast","VLG_SLOW_MS":"0","VLG_RATE":"50","VLG_SUBSCRIPTION_MODE":"local",
         "VLG_FIX_TOPIC":spec["routes"][0]["egress"]["fix_topic"],"ROS_DOMAIN_ID":str(args.domain),
         "RMW_IMPLEMENTATION":"rmw_fastrtps_cpp","ROS_LOG_DIR":str(out/"ros_logs"),
         "FASTRTPS_DEFAULT_PROFILES_FILE":str(ROOT/"deploy/fastdds-shm.xml")}
    env.pop("ROS_LOCALHOST_ONLY",None)
    manifest={"primary_offer_journal":args.experiment!="neighbor","experiment":args.experiment,"policy":args.policy,"fault":args.fault,"domain":args.domain,
              "locality":"same Linux kernel, synthetic sources, vSomeIP local, real Fast DDS",
              "matrix":args.matrix,"primary_hz":50,"telemetry_hz":args.telemetry_hz,"duration_s":args.duration,
              "binary_sha256":{n:hashlib.sha256(p.read_bytes()).hexdigest() for n,p in bins.items()},
              "complete":False,"clock":"same host CLOCK_MONOTONIC"}
    save(out/"manifest.json",manifest)
    scrape_hz=getattr(args,"scrape_hz",0)
    if not 0<=scrape_hz<=100:raise ValueError("scrape rate outside 0..100")
    port=exporter.free_port() if scrape_hz else 0
    manifest["scrape_hz"]=scrape_hz
    children={};optional=set()
    with ExitStack() as stack:
        scraper=exporter.Scraper(out,port,scrape_hz) if scrape_hz else None
        if scraper:stack.callback(scraper.stop)
        def start(name,exe,**over):
            c=Child(name,bins[exe],{**env,**over},out,stack);children[name]=c;return c
        def pause(seconds): wait(lambda:False,seconds,timeout_ok=True)
        def wait(check,seconds,timeout_ok=False):
            end=NOW()+int(seconds*1e9)
            while True:
                for c in children.values():
                    rc=c.poll()
                    if rc is not None and (c.role not in optional or rc!=c.expected_exit):
                        raise RuntimeError(f"{c.role} exited {rc}; {c.stderr}")
                if check():return
                if NOW()>=end:
                    if timeout_ok:return
                    raise RuntimeError("timed out waiting for process readiness")
                time.sleep(.01)
        def marker(c,msg,timeout=14):
            wait(lambda:msg in c.stderr.read_text(errors="replace"),timeout)
        def sender(name,source,route=1,**kwargs):
            if args.experiment!="neighbor" and name=="primary":kwargs["VLG_OFFER_JOURNAL"]=str(out/"primary.offers.csv")
            return start(name,"provider",VLG_APP_NAME="vlg-"+name,VLG_SOURCE_ID=str(source),
                         VLG_ROUTE_ID=str(route),**kwargs)
        def signal_child(c,sig):
            if sig==signal.SIGKILL:c.expected_exit=-int(sig)
            optional.add(c.role)
            at=NOW()
            if not c.signal_if_running(sig): raise RuntimeError(f"{c.role} already exited")
            return at
        def stop(c,sig=signal.SIGTERM):
            if c.poll() is None:signal_child(c,sig)
            wait(lambda:c.poll() is not None,8)
        try:
            rt=start("router","router");marker(rt,"VLG_ROUTER_STARTED")
            gw=start("gateway","gateway",VLG_METRICS_PORT=str(port),VLG_AUDIT_CSV=str(out/"gateway.routed.csv"))
            li=start("listener","listener",VLG_AUDIT_CSV=str(out/"listener.routed.csv"))
            marker(gw,"VLG_DDS_MATCHED")
            if scraper:scraper.start()
            pattern={}
            if args.experiment=="flap" or args.fault=="freeze":
                pattern=dict(VLG_PATTERN_WARM="60",VLG_FRESH_FOR="2",VLG_FREEZE_FOR="18",
                             VLG_PATTERN_CYCLES="5" if args.experiment=="flap" else "0")
                if args.fault=="freeze" and args.experiment!="flap":pattern.update(VLG_FREEZE_FOR="100000")
            if args.experiment=="neighbor":
                common=out/"plan.start"
                pattern.update(VLG_PLAN_PATH=str(common),VLG_COUNT=str(10+round(args.duration*50)))
            primary=sender("primary",1,VLG_ORIGIN_EPOCH="1" if args.matrix=="equal_epoch" else "8",**pattern)
            marker(primary,"VLG_ACTIVE_SENDING")
            if args.policy not in ("single","shared_fifo","per_route_isolated"):
                backup=sender("backup",2,VLG_ORIGIN_EPOCH="1");marker(backup,"VLG_ACTIVE_SENDING")
            if args.experiment=="neighbor":
                telemetry=sender("telemetry",10,2,VLG_RATE=str(args.telemetry_hz),VLG_PLAN_PATH=str(common),
                                 VLG_COUNT=str(10+round(args.duration*args.telemetry_hz)))
                marker(telemetry,"VLG_ACTIVE_SENDING")
            manifest["observation_start_ns"]=NOW()
            if args.experiment=="neighbor":
                start_ns=NOW()+150_000_000
                tmp=out/"plan.pending";tmp.write_text(str(start_ns)+"\n");tmp.replace(common)
                manifest["observation_start_ns"]=start_ns
                marker(primary,"VLG_PLAN_COMPLETE",args.duration+12)
                marker(telemetry,"VLG_PLAN_COMPLETE",args.duration+12)
                pause(.25) # drain first, then terminate sources and gateway
            elif args.matrix in ("both_down","expired_backup","emergency"):
                pause(.2)
                if args.matrix=="expired_backup":
                    manifest["backup_off_ns"]=signal_child(backup,signal.SIGTERM);pause(.4)
                manifest["fault_at_ns"]=NOW()
                if not primary.signal_if_running(signal.SIGSTOP):raise RuntimeError("primary not running")
                if args.matrix=="both_down":
                    manifest["backup_off_ns"]=signal_child(backup,signal.SIGTERM)
                elif args.matrix=="emergency":
                    pause(.38)
                    manifest["primary_resume_ns"]=NOW()
                    if not primary.signal_if_running(signal.SIGCONT):raise RuntimeError("primary disappeared")
                    pause(.055)
                    manifest["backup_off_ns"]=signal_child(backup,signal.SIGTERM)
                pause(args.duration)
                # Resolve the intentionally paused process without resuming its stream.
                if args.matrix!="emergency":signal_child(primary,signal.SIGKILL)
            elif args.experiment=="kill":
                if args.fault in ("kill","silence"):
                    pause(.35)
                    manifest["fault_at_ns"]=signal_child(primary,signal.SIGKILL if args.fault=="kill" else signal.SIGTERM)
                    wait(lambda:primary.poll() is not None,5)
                pause(args.duration)
            else:pause(args.duration)
            manifest["observation_end_ns"]=NOW()
            if args.experiment=="neighbor":
                # Receive/use can occur after the final send; the offered set is
                # selected by sequence after the ten warm-up frames, not wall rounding.
                manifest["planned_per_route"]={"1":round(50*args.duration),"2":round(args.telemetry_hz*args.duration)}
            for c in list(children.values()):
                if c.role not in ("gateway","listener","router") and c.poll() is None:stop(c)
            pause(.22)
            if scraper:scraper.snapshot()  # after producers exit and drain, before gateway stops
            stop(gw);pause(.10);stop(li);stop(rt)
            manifest["resources"]={n:c.rusage for n,c in children.items()}
            manifest["complete"]=True
        finally:
            for c in reversed(list(children.values())):
                if c.poll() is None:
                    c.signal_if_running(signal.SIGCONT)
                    c.signal_if_running(signal.SIGTERM)
            deadline=NOW()+int(3e9)
            for c in children.values():
                while c.poll() is None and NOW()<deadline:time.sleep(.01)
                if c.poll() is None:
                    c.signal_if_running(signal.SIGKILL)
                    while c.poll() is None:time.sleep(.01)
            save(out/"manifest.json",manifest)
    report=summarize(out)
    save(out/"summary.json",report)
    if report["errors"]:raise RuntimeError("; ".join(report["errors"][:5]))
    print(json.dumps({k:report[k] for k in ("errors","metrics")}))


def summarize(out):
    m=json.loads((out/"manifest.json").read_text());s=json.loads((out/"routes.json").read_text())
    cfg={r["route_id"]:r["deadline_ms"] for r in s["routes"]}
    ha={r["route_id"]:[src["source_id"] for src in r["sources"]] for r in s["routes"] if r["failover"]["enabled"]}
    audit=audit_routes(out/"gateway.routed.csv",{"fast":out/"listener.routed.csv"},cfg,ha)
    source_files={(1,1):out/"primary.csv"}
    if (out/"backup.csv").exists():source_files[(1,2)]=out/"backup.csv"
    if (out/"telemetry.csv").exists():source_files[(2,10)]=out/"telemetry.csv"
    ji=out/"primary.offers.csv"
    if m.get("primary_offer_journal") and not ji.is_file():raise ValueError("missing required source intent journal")
    j={(1,1):ji} if ji.is_file() else {}
    killed={(1,1)} if m.get("resources",{}).get("primary",{}).get("exit_code")==-9 else set()
    audit["source_coverage"],extra=compare_senders(out/"gateway.routed.csv",source_files,j,killed)
    err=list(audit["errors"])
    if extra:err.append(f"{extra} received identities absent from sender records")
    if not m["complete"]:err.append("incomplete run")
    g=[r for r in rows(out/"gateway.routed.csv") if r["route"]==1]
    u=[r for r in rows(out/"listener.routed.csv") if r["kind"]=="use" and r["outcome"]=="accepted"]
    f=[r for r in g if r["kind"]=="terminal" and r["outcome"]=="forwarded"]
    sw=[r for r in g if r["kind"]=="transition"]
    start,end=m["observation_start_ns"],m["observation_end_ns"]
    fault=m.get("fault_at_ns")
    with (out/"primary.csv").open(newline="") as stream: sent=list(csv.DictReader(stream))
    if not fault and (m["experiment"]=="flap" or m["fault"]=="freeze"):
        fault=next((int(r["at_ns"]) for r in sent if r["decision"]=="stale"),None)
        if not fault:err.append("no observed freeze injection")
    def span(a,b):return (b-a)/1e6 if a is not None and b is not None else None
    backup=next((r for r in sw if fault and r["at_ns"]>=fault and r["active_source"]==2),None)
    det=backup["at_ns"] if backup else None
    before=[r["captured_ns"] for r in g if r["kind"]=="receive" and r["source"]==1 and r["outcome"]=="accepted" and det and r["at_ns"]<=det]
    bf=next((r["at_ns"] for r in f if det and r["at_ns"]>=det and r["source"]==2),None)
    bu=next((r["at_ns"] for r in u if bf and r["at_ns"]>=bf and r["source"]==2),None)
    window=[r for r in f if start<=r["at_ns"]<=end]
    uses=[r for r in u if start<=r["captured_ns"]<=end]
    ps=sum(start<=int(r["captured_ns"])<=end and r["decision"]=="fresh" for r in sent)
    active_ms=span(start,end)
    mtr={"primary_failure_detect_ms":span(max(before) if before else None,det),
         "decision_to_backup_ms":0.0 if det else None,"decision_to_first_forward_ms":span(det,bf),
         "fault_to_first_backup_use_ms":span(fault,bu),"fault_at_ns":fault,"detection_ns":det,
         "backup_forward_ns":bf,"backup_use_ns":bu,"max_output_gap_ms":max((span(a["at_ns"],b["at_ns"]) for a,b in zip(window,window[1:])),default=None),
         "observation_ms":active_ms,"accepted_uses":len(uses),"primary_sent_fresh":ps,
         "coverage_vs_50Hz":len(uses)/(active_ms*.05) if active_ms else None,
         "end_gap_ms":span(window[-1]["at_ns"],end) if window else active_ms,
         "switches_after_fault":[[r["previous_source"],r["active_source"],r["outcome"],r["at_ns"]] for r in sw if fault and fault<=r["at_ns"]<=end],
         "use_age_p99_ms":percentile([(r["at_ns"]-r["captured_ns"])/1e6 for r in uses],.99),
         "gateway_cpu_pct":m["resources"]["gateway"]["mean_cpu_pct_one_core"],
         "gateway_peak_rss_mib":m["resources"]["gateway"]["peak_rss_mib"]}
    # A single-source arm never forwards again after the kill: report its
    # right-censored outage separately instead of pretending it recovered.
    mtr["largest_observed_silence_ms"]=max(mtr["max_output_gap_ms"] or 0,mtr["end_gap_ms"])
    if m["experiment"]=="flap":
        last_replay=max((int(r["at_ns"]) for r in sent if r["decision"]=="stale"),default=None)
        stable=next((int(r["at_ns"]) for r in sent if last_replay and int(r["at_ns"])>last_replay and r["decision"]=="fresh"),None)
        mtr["stable_primary_from_ns"]=stable
        mtr["early_primary_switches"]=sum(1 for r in sw if r["previous_source"]==2 and r["active_source"]==1 and stable and r["at_ns"]<stable)
        if m["policy"]=="hysteresis" and mtr["early_primary_switches"]:err.append("premature primary restoration")
    if m["experiment"]=="kill" and m["fault"]=="kill" and m.get("matrix","normal") in ("normal","equal_epoch"):
        if m["resources"]["primary"]["exit_code"]!=-9:err.append("process not killed with SIGKILL")
        if not sent or fault-int(sent[-1]["at_ns"])>100_000_000:err.append("primary not actively sending at kill")
    if m["policy"]=="single" and any(r["source"]==2 for r in f):err.append("single-source leaked alternate fix")
    if m["policy"] in ("dual","immediate","hysteresis") and m.get("matrix","normal") not in ("both_down","expired_backup") and not bu:err.append("no accepted backup use after fault")
    if m["experiment"]=="flap":
        if not any(r["previous_source"]==2 and r["active_source"]==1 and r["at_ns"]<=end for r in sw):
            err.append("primary did not demonstrably recover")
    mode=m.get("matrix","normal")
    if mode in ("both_down","expired_backup"):
        no_valid=next((r for r in sw if fault and fault<=r["at_ns"]<=end and r["active_source"]==0),None)
        if not no_valid or any(r["at_ns"]>=no_valid["at_ns"] and r["at_ns"]<=end for r in f):err.append("stale sources continued to publish")
        if mode=="expired_backup" and any(r["at_ns"]>=fault and r["source"]==2 for r in f):err.append("expired backup selected")
    if mode=="emergency":
        if not any(r["outcome"]=="backup_failed" and r["active_source"]==1 and r["at_ns"]<=end for r in sw):err.append("no emergency primary failback")
    if mode=="equal_epoch" and {r["origin_epoch"] for r in f}!={1}:err.append("equal epoch condition not met")
    if m["experiment"]=="neighbor" and (not ps or not uses):err.append("empty critical observation window")
    if audit["consumers"]["fast"]["counts"].get("older_epoch",0):err.append("older backup epoch wrongly rejected")
    if m["experiment"]=="neighbor":
        offered={}
        for route,role in ((1,"primary"),(2,"telemetry")):
            with (out/(role+".csv")).open(newline="") as stream:records=[r for r in csv.DictReader(stream) if int(r["sequence"])>=10]
            expect=m["planned_per_route"][str(route)]
            if len(records)!=expect or [int(r["sequence"]) for r in records]!=list(range(10,10+expect)):
                err.append(f"{role}: offered workload differs from plan")
            offered[str(route)]=len(records)
        core=[r for r in g if r["kind"]=="terminal" and r["origin_seq"]>=10]
        actual=[r for r in u if r["origin_seq"]>=10]
        forwarded=[r for r in core if r["outcome"]=="forwarded"]
        exp=m["planned_per_route"]["1"]
        mtr.update(offered=offered,critical_expected=exp,critical_forwarded=len(forwarded),critical_used=len(actual),
                   critical_valid_delivery_ratio=len(actual)/exp,
                   critical_queue_expiry_ratio=sum(r["outcome"]=="expired_in_queue" for r in core)/exp,
                   critical_receive_expiry_ratio=sum(r["kind"]=="receive" and r["outcome"]=="expired" and r["origin_seq"]>=10 for r in g)/exp,
                   critical_publish_age_p99_ms=percentile([(r["at_ns"]-r["captured_ns"])/1e6 for r in forwarded],.99),
                   critical_use_age_p99_ms=percentile([(r["at_ns"]-r["captured_ns"])/1e6 for r in actual],.99))
    if m.get("scrape_hz"):
        if __package__:from .metrics_audit import verify
        else:from metrics_audit import verify
        mtr["exporter"]=verify(out)
    return {"schema":1,"errors":err,"metrics":mtr,"audit":audit}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--out",type=Path,required=True);p.add_argument("--bin-dir",type=Path,required=True)
    p.add_argument("--experiment",choices=("kill","flap","neighbor"),default="kill")
    p.add_argument("--policy",choices=("single","dual","immediate","hysteresis","shared_fifo","per_route_isolated"),default="dual")
    p.add_argument("--fault",choices=("kill","silence","freeze"),default="kill");p.add_argument("--domain",type=int,default=81)
    p.add_argument("--duration",type=float,default=2.0);p.add_argument("--telemetry-hz",type=int,default=2000);p.add_argument("--tick",type=int,default=2)
    p.add_argument("--matrix",choices=("normal","equal_epoch","both_down","expired_backup","emergency"),default="normal")
    p.add_argument("--scrape-hz",type=int,default=0,help="0 disables the exporter; 1..100 concurrently scrapes local metrics")
    a=p.parse_args()
    if a.matrix!="normal" and (a.experiment!="kill" or a.policy!="dual"):p.error("matrix cases require dual kill topology")
    policies={"kill":("single","dual"),"flap":("immediate","hysteresis"),"neighbor":("shared_fifo","per_route_isolated")}
    if a.policy not in policies[a.experiment] or not 0<a.duration<=180 or not 1000<=a.telemetry_hz<=8000 or not 0<=a.domain<=100:
        p.error("invalid experiment, paired policy, bounded rate, duration or local domain")
    run(a)
if __name__=="__main__":main()
