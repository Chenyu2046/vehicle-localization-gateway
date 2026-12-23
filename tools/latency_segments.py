"""Attribute the actual rank-P99 frame's measured age; never add marginal P99s."""
import argparse
import json
import math
from pathlib import Path

if __package__:
    from .routed_report import rows
else:
    from routed_report import rows


def explain(records, route=1, first_sequence=10):
    timing=[]
    for r in records:
        if (r["route"]!=route or r["kind"]!="terminal" or r["outcome"]!="forwarded"
                or r["origin_seq"]<first_sequence):
            continue
        points=[r[k] for k in ("captured_ns","arrival_ns","decision_ns","at_ns")]
        parts=[q-p for p,q in zip(points,points[1:])]
        if any(d<0 for d in parts):raise ValueError("non-monotonic timing ledger")
        timing.append((sum(parts),r["origin_seq"],r["source"],r["origin_epoch"],parts))
    if not timing:raise ValueError("no forwarded samples in production measurement window")
    timing.sort()
    rank=math.ceil(.99*len(timing))
    age,seq,src,epoch,segments=timing[rank-1]
    return {"measured_forwards":len(timing),"nearest_rank":rank,"route":route,"source":src,
            "origin_epoch":epoch,"origin_sequence":seq,"publish_age_ms":age/1e6,
            "capture_to_ingress_callback_ms":segments[0]/1e6,
            "ingress_callback_to_decision_ms":segments[1]/1e6,
            "decision_to_dispatch_ms":segments[2]/1e6}


def paired(root):
    plan=json.loads((root/"plan.json").read_text())
    pairs=[]
    for i in range(1,plan["pairs"]+1):
        arms={}
        for arm in ("off","on"):
            d=root/f"pair-{i}"/arm
            arms[arm]=explain(rows(d/"gateway.routed.csv"))
            public=json.loads((d/"summary.json").read_text())["metrics"]["critical_publish_age_p99_ms"]
            if abs(public-arms[arm]["publish_age_ms"])>1e-9:
                raise ValueError("published P99 disagrees with rank on raw ledger")
        pairs.append(arms)
    return {"pairs":pairs,"scope":"per-arm actual rank-P99 sample, not the sum of marginal percentiles; no causal inference"}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exporter_series",type=Path)
    print(json.dumps(paired(parser.parse_args().exporter_series),indent=2,sort_keys=True))
