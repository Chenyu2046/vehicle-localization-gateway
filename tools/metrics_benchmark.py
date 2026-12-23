#!/usr/bin/env python3
"""Paired local exporter overhead, not a comparison of different queue schedulers."""
import argparse,json,statistics
from pathlib import Path
if __package__:
    from .paired_design import exact_pairs,recorded_order,shared_inputs
    from .routed_run import run,save,summarize
else:
    from paired_design import exact_pairs,recorded_order,shared_inputs
    from routed_run import run,save,summarize

def compare(out,n,threshold_ms):
    plan=json.loads((out/"plan.json").read_text())
    if (plan["pairs"],plan["margin_ms"],plan["order"])!=(n,threshold_ms,"off/on then on/off, alternating"):
        raise ValueError("altered exporter treatment declaration")
    exact_pairs(out,n)
    pairs=[]; previous_end=0; build=None
    for i in range(n):
        d=out/f"pair-{i+1}";a,b=d/"off",d/"on"
        muts=[json.loads((arm/"manifest.json").read_text()) for arm in (a,b)]
        shared_inputs(d,("off","on"))
        previous_end=recorded_order(muts if i%2==0 else muts[::-1],previous_end)
        if build is None:build=muts[0]["binary_sha256"]
        if muts[0]["binary_sha256"]!=build:raise ValueError("binary changed within series")
        if (muts[0]["primary_hz"],muts[0]["telemetry_hz"],muts[0]["duration_s"])!=(50,plan["telemetry_hz"],plan["duration"]):raise ValueError("run does not match declared load")
        for field in ("domain","experiment","matrix","binary_sha256","duration_s","planned_per_route","primary_hz","telemetry_hz","policy"):
            if muts[0][field]!=muts[1][field]:raise ValueError(f"not comparable: {field}")
        if muts[0]["scrape_hz"]!=0 or muts[1]["scrape_hz"]!=plan["scrape_hz"] or plan["scrape_hz"]<=0:raise ValueError("incorrect treatment")
        rows=[summarize(arm) for arm in (a,b)]
        if any(r["errors"] for r in rows):raise ValueError("raw route reconciliation failed")
        arms=[r["metrics"] for r in rows]
        if arms[0]["offered"]!=arms[1]["offered"]:raise ValueError("different workloads")
        def select(x):return {k:x[k] for k in ("critical_publish_age_p99_ms","critical_valid_delivery_ratio","gateway_cpu_pct","gateway_peak_rss_mib")}
        pairs.append({"off":select(arms[0]),"on":select(arms[1]),"exporter":arms[1]["exporter"],
                      "critical_p99_delta_ms":arms[1]["critical_publish_age_p99_ms"]-arms[0]["critical_publish_age_p99_ms"]})
    median=statistics.median(p["critical_p99_delta_ms"] for p in pairs)
    return {"complete":True,"pairs":pairs,"paired_median_critical_p99_delta_ms":median,
            "predeclared_absolute_margin_ms":threshold_ms,"observed_within_margin":median<=threshold_ms,
            "scope":"Paired median on this synthetic workload, not a statistical proof of zero cost."}

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--bin-dir",type=Path,default=Path("build"));p.add_argument("--domain",type=int,default=85)
    p.add_argument("--repeats",type=int,default=5);p.add_argument("--telemetry-hz",type=int,default=4000)
    p.add_argument("--duration",type=float,default=3.0);p.add_argument("--scrape-hz",type=int,default=20)
    p.add_argument("--margin-ms",type=float,default=2.0);p.add_argument("--check-only",action="store_true")
    a=p.parse_args(argv);out=a.out.resolve()
    if not(1<=a.repeats<=20 and 1<=a.duration<=30 and 1<=a.scrape_hz<=100 and 1000<=a.telemetry_hz<=8000 and 0<=a.domain<=100 and 0<=a.margin_ms<=20):
        p.error("out of range")
    if a.check_only:
        plan=json.loads((out/"plan.json").read_text())
        if plan["pairs"]!=a.repeats or plan["margin_ms"]!=a.margin_ms:p.error("replay must use originally declared pair count and margin")
        result=compare(out,a.repeats,a.margin_ms);print(json.dumps(result));return
    out.mkdir(parents=True,exist_ok=False);save(out/"plan.json",{"pairs":a.repeats,"margin_ms":a.margin_ms,"scrape_hz":a.scrape_hz,
           "duration":a.duration,"telemetry_hz":a.telemetry_hz,"order":"off/on then on/off, alternating"})
    for idx in range(a.repeats):
        pair=out/f"pair-{idx+1}";pair.mkdir()
        for arm in (("off","on") if idx%2==0 else ("on","off")):
            run(argparse.Namespace(**{**vars(a),"out":pair/arm,"experiment":"neighbor","fault":"kill","tick":2,"matrix":"normal",
                         "scrape_hz":a.scrape_hz if arm=="on" else 0,"policy":"per_route_isolated"}))
    result=compare(out,a.repeats,a.margin_ms);save(out/"summary.json",result)
    print("Reconciled",a.repeats,"pairs; median on-minus-off P99 ms:",result["paired_median_critical_p99_delta_ms"])
if __name__=="__main__":main()
