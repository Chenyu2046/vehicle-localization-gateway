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


class RecoveryWindows:
    """A later fault cannot supply a missing use for an earlier recovery."""
    def __init__(self, faults, swaps, start, end, require_clean=True):
        self.periods=[]
        actual=[s for s in swaps if s[1]!=s[2] and start<=s[0]<end]
        expected=[]
        for i,evt in enumerate(faults):
            fault,resume=evt["fault_ns"],evt["recovery_start_ns"]
            until=faults[i+1]["fault_ns"] if i+1<len(faults) else end
            require(start<=fault<resume<until,"overlapping or reversed fault windows")
            hand=[s for s in actual if fault<=s[0]<resume and s[1:3]==[1,2]]
            back=[s for s in actual if resume<=s[0]<until and s[1:3]==[2,1]]
            require(len(hand)==1 and len(back)==1,"missing/repeated source handover in its own window")
            expected.extend([hand[0],back[0]])
            self.periods.append(dict(kind=evt["case"],fault=fault,resume=resume,until=until,
                                     hand=hand[0][0],back=back[0][0],backup=None,primary=None))
        self.extra=[s for s in actual if s not in expected]
        if require_clean:require(not self.extra,f"unplanned transitions in observation window: {self.extra[:8]}")

    def use(self,source,dispatched,used):
        require(dispatched<=used,"consumer timestamp predates its publish")
        for p in self.periods:
            if source==2 and p["backup"] is None and p["hand"]<=dispatched<=used<p["resume"]:
                p["backup"]=used
            if source==1 and p["primary"] is None and p["back"]<=dispatched<=used<p["until"]:
                p["primary"]=used

    def report(self):
        result=[]
        for i,p in enumerate(self.periods):
            require(p["backup"] is not None and p["primary"] is not None,f"missing real consumer recovery for fault {i}")
            result.append({"kind":p["kind"],"fault_to_accepted_backup_ms":(p["backup"]-p["fault"])/1e6,
                           "resume_to_accepted_primary_ms":(p["primary"]-p["resume"])/1e6})
        return result


def verify(out,require_clean=True):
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
    recovery=RecoveryWindows(faults,swaps,m["observation_start_ns"],m["observation_end_ns"],require_clean)
    for r in rows(out/"listener.routed.csv"):
        if r["kind"]=="delivery":
            require(prev is None,"delivery without previous use");oid=output_id(r)
            while f is not None and output_id(f)<oid:f=next(forwarded,None)
            require(f is not None and output_id(f)==oid and identity(f)==identity(r),"unpublished/duplicate delivery")
            prev=(oid,identity(r));dispatch=f["at_ns"];f=next(forwarded,None);delivered+=1
        else:
            require(r["kind"]=="use" and prev==(output_id(r),identity(r)),"unmatched use");prev=None
            if r["outcome"]!="accepted":continue
            ns=r["at_ns"]-r["captured_ns"];require(0<=ns<200_000_000,"stale accepted use")
            accepted_ages[(ns+999)//1000]+=1;used+=1
            recovery.use(r["source"],dispatch,r["at_ns"])
    require(prev is None and delivered and used,"missing consumer activity")
    per_fault=recovery.report()
    with (out/"liveness.csv").open() as src:heart=list(csv.DictReader(src))
    envelope=liveness_envelope(heart,m["observation_start_ns"],m["observation_end_ns"],m["gateway_pid"])
    return {"complete":True,"clean_fault_window":not recovery.extra,"unplanned_transitions":recovery.extra,"measured_seconds":actual,"faults":per_fault,"accepted":verdicts["accepted"],
           "received_by_source":dict(received),"offered_not_observed_by_source":dict(not_observed),"unconfirmed_prekill_intents":pending_offers,"terminal":dict(outcomes),
           "unaccounted_outcomes":len(pending),"max_pending":max_pending,"delivered":delivered,"accepted_uses":used,
           "publish_p99_ms_rounded_up_to_us":summarize_age(bins),"use_p99_ms_rounded_up_to_us":summarize_age(accepted_ages),
           "max_publish_age_ms":max_age/1e6,"gateway_pid_samples":len(heart),"liveness":envelope,"gateway_peak_rss_mib":m["resources"]["gateway"]["peak_rss_mib"],
           "gateway_mean_cpu_pct_one_core":m["resources"]["gateway"]["mean_cpu_pct_one_core"],"exporter":verify_exporter(out)}

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("out",type=Path)
    p.add_argument("--describe-unplanned",action="store_true",help="emit diagnostics even for extra switches; still exit nonzero for an unclean run")
    args=p.parse_args();result=verify(args.out,require_clean=not args.describe_unplanned)
    print(json.dumps(result,indent=2));raise SystemExit(0 if result["clean_fault_window"] else 3)
