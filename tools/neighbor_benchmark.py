"""Paired A/B driver for real 50 Hz critical + high-rate telemetry workloads."""
import argparse
import json
import statistics
from pathlib import Path
if __package__:
    from .paired_design import exact_pairs,recorded_order,shared_inputs
    from .routed_run import run,save,summarize
else:
    from paired_design import exact_pairs,recorded_order,shared_inputs
    from routed_run import run,save,summarize

POLICIES=("shared_fifo","per_route_isolated")
KEYS=("critical_publish_age_p99_ms","critical_use_age_p99_ms","critical_queue_expiry_ratio",
      "critical_receive_expiry_ratio","critical_valid_delivery_ratio","gateway_cpu_pct","gateway_peak_rss_mib")


def order(index):
    return POLICIES if index%2==0 else POLICIES[::-1]


def compare(pair):
    arms={}
    manifests={}
    shared_inputs(pair,POLICIES,scheduler_treatment=True)
    for policy in POLICIES:
        p=pair/policy
        manifests[policy]=json.loads((p/"manifest.json").read_text())
        r=summarize(p)
        if r["errors"]:raise ValueError(f"{p}: {r['errors']}")
        arms[policy]=r["metrics"]
    a,b=POLICIES
    for key in ("domain","experiment","matrix","binary_sha256","primary_hz","telemetry_hz","duration_s","planned_per_route"):
        if manifests[a][key]!=manifests[b][key]:raise ValueError(f"arm mismatch: {key}")
    if arms[a]["offered"]!=arms[b]["offered"]:raise ValueError("different measured send populations")
    return {"arms":arms,"delta_isolated_minus_shared":{k:arms[b][k]-arms[a][k] for k in KEYS}}


def summarize_batch(out,n):
    if not 1<=n<=50:raise ValueError("out of range")
    exact_pairs(out,n)
    pairs=[]; previous_end=0; workload=None
    for i in range(n):
        d=out/f"pair-{i+1}"
        runs=[json.loads((d/arm/"manifest.json").read_text()) for arm in order(i)]
        previous_end=recorded_order(runs,previous_end)
        current=tuple(runs[0][k] for k in ("domain","duration_s","binary_sha256","primary_hz","telemetry_hz","planned_per_route"))
        if workload is None:workload=current
        if current!=workload:raise ValueError("load or binary changed across pairs")
        pairs.append(compare(d))
    return {"schema":1,"complete":True,"pairs":n,"pair_results":pairs,
            "explanation":"medians across matched, alternating A/B pairs; no improvement threshold assumed",
            "median":{p:{k:statistics.median(x["arms"][p][k] for x in pairs) for k in KEYS} for p in POLICIES},
            "paired_median_delta_isolated_minus_shared":{k:statistics.median(x["delta_isolated_minus_shared"][k] for x in pairs) for k in KEYS}}


def main(args=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--axis",choices=("noisy-neighbor",),default="noisy-neighbor")
    p.add_argument("--out",required=True,type=Path);p.add_argument("--bin-dir",default=Path("build"),type=Path)
    p.add_argument("--repeats",type=int,default=5);p.add_argument("--telemetry-hz",type=int,default=4000)
    p.add_argument("--duration",type=float,default=3);p.add_argument("--domain",type=int,default=84)
    p.add_argument("--check-only",action="store_true",help="recompute from existing raw traces; never write into the run")
    a=p.parse_args(args)
    if not (1<=a.repeats<=50 and 1000<=a.telemetry_hz<=8000 and 1<=a.duration<=120 and 0<=a.domain<=100):p.error("workload out of range")
    out=a.out.resolve()
    if a.check_only:
        print(json.dumps(summarize_batch(out,a.repeats),sort_keys=True));return
    out.mkdir(parents=True,exist_ok=False)
    status={"complete":False,"requested_pairs":a.repeats,"finished":[]}
    save(out/"summary.json",status)
    try:
        for i in range(a.repeats):
            pair=out/f"pair-{i+1}";pair.mkdir()
            for policy in order(i):
                print(f"{pair.name} {policy} {a.telemetry_hz} Hz",flush=True)
                run(argparse.Namespace(**{**vars(a),"experiment":"neighbor","fault":"kill","matrix":"normal","policy":policy,
                                         "out":pair/policy,"tick":2}))
            save(pair/"comparison.json",compare(pair));status["finished"].append(pair.name);save(out/"summary.json",status)
        result=summarize_batch(out,a.repeats);save(out/"summary.json",result)
    except Exception as problem:
        status["error"]=str(problem);save(out/"summary.json",status);raise
    print(f"PASS {a.repeats} paired tests; {out/'summary.json'}",flush=True)
if __name__=="__main__":main()
