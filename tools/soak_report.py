#!/usr/bin/env python3
"""Stream exact admission/accounting joins for a long run. No duration-sized identity map."""
import argparse,csv,json,math
from collections import Counter
from pathlib import Path
if __package__:
    from .routed_report import rows,identity,output_id,TERMINAL,source_attempts,ActiveSourceLedger
    from .metrics_audit import verify as verify_exporter
else:
    from routed_report import rows,identity,output_id,TERMINAL,source_attempts,ActiveSourceLedger
    from metrics_audit import verify as verify_exporter

def require(value,why):
    if not value:raise ValueError(why)

def source_stream(paths,resources,pending):
    # Each restart has a new epoch. The real local TCP/vSomeIP source sends
    # monotonically ordered acquisitions; this soak does not inject replays.
    last=None
    for path in paths:
        journal=path.with_suffix(".offers.csv")
        offer_tail=[]
        for k,_ in source_attempts(path,journal if journal.exists() else None,resources[path.stem]["exit_code"]==-9,offer_tail):
            require(last is None or k>last,"source acquisition regressed")
            last=k;yield k
        if offer_tail:pending[path.stem]=offer_tail

def summarize_age(bins):
    count=sum(bins.values());need=math.ceil(.99*count);seen=0
    for k in sorted(bins):
        seen+=bins[k]
        if seen>=need:return k/1000
    return None

def liveness_envelope(samples, start, end, pid):
    require(bool(samples) and all(int(s["gateway_pid"])==pid for s in samples),"gateway process changed")
    times=[int(s["monotonic_ns"]) for s in samples]
    require(times==sorted(set(times)) and start<=times[0]<=times[-1]<=end,"invalid liveness timeline")
    gaps=[b-a for a,b in zip([start]+times,times+[end])]
    # Sampling cadence is 5s; permit scheduler/fault handling stalls but reject
    # evidence with a silent multi-minute hole. RSS is observational, not a leak proof.
    require(max(gaps)<=20_000_000_000,"unobserved liveness gap exceeds 20 seconds")
    require(len(times)>=max(1,(end-start)//10_000_000_000),"insufficient periodic liveness samples")
    rss=[int(s["rss_kib"]) for s in samples]
    require(min(rss)>0,"invalid gateway RSS")
    return {"samples":len(times),"max_gap_seconds":max(gaps)/1e9,"first_rss_mib":rss[0]/1024,
            "last_rss_mib":rss[-1]/1024,"sampled_rss_min_mib":min(rss)/1024,"sampled_rss_max_mib":max(rss)/1024,
            "min_observed_free_disk_mib":min(int(s["disk_free_bytes"]) for s in samples)/1024**2}


def verify(out):
    out=Path(out);m=json.loads((out/"manifest.json").read_text())
    require(m["complete"],"incomplete real process run")
    actual=(m["observation_end_ns"]-m["observation_start_ns"])/1e9
    require(actual>=m["duration_s"],"time window shorter than requested")
    faults=m["faults"];require(len(faults)==m["planned_faults"],"missing injection")
    require(all(v["exit_code"]==v["expected_exit_code"] for v in m["resources"].values()),"unexpected process exit")
    primary=sorted((p for p in out.glob("primary-*.csv") if not p.name.endswith(".offers.csv")),key=lambda p:int(p.stem.rsplit("-",1)[-1]))
    if m.get("primary_offer_journals"):
        require(all(p.with_suffix(".offers.csv").is_file() for p in primary),"missing required source intent journal")
    pending_offers={}
    streams={1:source_stream(primary,m["resources"],pending_offers),2:source_stream([out/"backup.csv"],m["resources"],pending_offers)}
    next_send={s:next(records,None) for s,records in streams.items()};not_observed=Counter()
    pending=set();received=Counter();outcomes=Counter();verdicts=Counter();max_pending=0;last_id=None;last_capture=0
    active=ActiveSourceLedger({1:{1,2}});swaps=[];bins=Counter();max_age=0
    for r in rows(out/"gateway.routed.csv"):
        active.check(r)
        require(r["route"]==1,"unexpected route");src=r["source"];origin=identity(r);at=r["at_ns"];outcome=r["outcome"]
        if r["kind"]=="transition":
            swaps.append([at,r["previous_source"],r["active_source"],outcome]);continue
        if r["kind"]=="receive":
            require(r["arrival_ns"]<=r["decision_ns"]==at,"incorrect ingress clock order");goal=origin[2:]
            while next_send[src] is not None and next_send[src]<goal:
                not_observed[src]+=1;next_send[src]=next(streams[src],None)
            require(next_send[src]==goal,f"unoffered or out-of-order input: {origin}");next_send[src]=next(streams[src],None)
            received[src]+=1;verdicts[outcome]+=1
            if outcome=="accepted":
                require(origin not in pending,"duplicate pending sample");pending.add(origin);max_pending=max(max_pending,len(pending))
            continue
        require(r["kind"]=="terminal" and outcome in TERMINAL,"unexpected terminal event")
        require(origin in pending,f"unknown or duplicate terminal: {origin}");pending.remove(origin);outcomes[outcome]+=1
        if outcome=="forwarded":
            oid=output_id(r);require(last_id is None or oid>last_id,"regressing output identity")
            require(r["captured_ns"]>=last_capture,"capture regression");last_id=oid;last_capture=r["captured_ns"]
            ns=at-last_capture;require(0<=ns<200_000_000,"stale forward")
            bins[(ns+999)//1000]+=1;max_age=max(max_age,ns)
    for src in streams:
        if next_send[src] is not None:not_observed[src]+=1+sum(1 for _ in streams[src])
    require(not pending and sum(outcomes.values())==verdicts["accepted"],"missing terminal")
    forwarded=(r for r in rows(out/"gateway.routed.csv") if r["kind"]=="terminal" and r["outcome"]=="forwarded")
    f=next(forwarded,None);prev=None;delivered=0;used=0;accepted_ages=Counter()
    backup_use=[None]*len(faults);primary_use=[None]*len(faults)
    for r in rows(out/"listener.routed.csv"):
        if r["kind"]=="delivery":
            require(prev is None,"delivery without previous use");oid=output_id(r)
            while f is not None and output_id(f)<oid:f=next(forwarded,None)
            require(f is not None and output_id(f)==oid and identity(f)==identity(r),"unpublished/duplicate delivery")
            prev=(oid,identity(r));f=next(forwarded,None);delivered+=1
        else:
            require(r["kind"]=="use" and prev==(output_id(r),identity(r)),"unmatched use");prev=None
            if r["outcome"]!="accepted":continue
            ns=r["at_ns"]-r["captured_ns"];require(0<=ns<200_000_000,"stale accepted use")
            accepted_ages[(ns+999)//1000]+=1;used+=1
            for i,evt in enumerate(faults):
                if evt["fault_ns"]<=r["at_ns"]<=evt["recovery_start_ns"] and r["source"]==2 and backup_use[i] is None:backup_use[i]=r["at_ns"]
                if evt["recovery_start_ns"]<=r["at_ns"] and r["source"]==1 and primary_use[i] is None:primary_use[i]=r["at_ns"]
    require(prev is None and delivered and used,"missing consumer activity")
    per_fault=[]
    for i,evt in enumerate(faults):
        require(backup_use[i] is not None and primary_use[i] is not None,f"missing real consumer recovery for fault {i}")
        handover=[s for s in swaps if evt["fault_ns"]<=s[0]<evt["recovery_start_ns"] and s[1:3]==[1,2]]
        require(len(handover)==1,"missing/duplicate primary-to-backup transition")
        until=faults[i+1]["fault_ns"] if i+1<len(faults) else m["observation_end_ns"]
        restore=[s for s in swaps if evt["recovery_start_ns"]<=s[0]<until and s[1:3]==[2,1]]
        require(len(restore)==1,"unexpected restore count")
        per_fault.append({"kind":evt["case"],"fault_to_accepted_backup_ms":(backup_use[i]-evt["fault_ns"])/1e6,
                          "resume_to_accepted_primary_ms":(primary_use[i]-evt["recovery_start_ns"])/1e6})
    with (out/"liveness.csv").open() as src:heart=list(csv.DictReader(src))
    envelope=liveness_envelope(heart,m["observation_start_ns"],m["observation_end_ns"],m["gateway_pid"])
    return {"complete":True,"measured_seconds":actual,"faults":per_fault,"accepted":verdicts["accepted"],
           "received_by_source":dict(received),"offered_not_observed_by_source":dict(not_observed),"unconfirmed_prekill_intents":pending_offers,"terminal":dict(outcomes),
           "unaccounted_outcomes":len(pending),"max_pending":max_pending,"delivered":delivered,"accepted_uses":used,
           "publish_p99_ms_rounded_up_to_us":summarize_age(bins),"use_p99_ms_rounded_up_to_us":summarize_age(accepted_ages),
           "max_publish_age_ms":max_age/1e6,"gateway_pid_samples":len(heart),"liveness":envelope,"gateway_peak_rss_mib":m["resources"]["gateway"]["peak_rss_mib"],
           "gateway_mean_cpu_pct_one_core":m["resources"]["gateway"]["mean_cpu_pct_one_core"],"exporter":verify_exporter(out)}

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("out",type=Path);print(json.dumps(verify(p.parse_args().out),indent=2))
