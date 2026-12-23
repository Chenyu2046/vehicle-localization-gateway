"""Read the gateway's local exporter; independently recompute every series from raw CSV."""
import csv
import http.client
import json
import re
import socket
import threading
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
if __package__:
    from .routed_report import rows
else:
    from routed_report import rows

BOUNDS=("0.001","0.005","0.01","0.025","0.05","0.1","0.2","0.5","+Inf")
REJECT=("duplicate","older_epoch","out_of_order","expired","invalid")
OUTCOMES=("superseded","expired_in_queue","standby_discarded","rate_limited_discarded","position_inconsistent","shutdown_discarded","publish_failed")
SWITCH=("primary_stale","primary_recovered","backup_failed","primary_unavailable","other")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def get(port,path):
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=.8)
    try:
        c.request("GET",path);res=c.getresponse()
        body=res.read(2_000_001)
        if res.status!=200 or len(body)>2_000_000:raise ValueError(f"scrape {path}: HTTP {res.status} or oversized response")
        return body.decode()
    finally:c.close()


class Scraper:
    def __init__(self,out,port,hz):
        if not 1<=hz<=100:raise ValueError("scrape rate must be 1..100 Hz")
        self.out=out;self.port=port;self.hz=hz;self.halt=threading.Event();self.error=None;self.count=0
        self.thread=threading.Thread(target=self.loop,name="vlg-local-scrape")
    def start(self):self.thread.start()
    def loop(self):
        try:
            with (self.out/"scrapes.csv").open("x",newline="") as f:
                writer=csv.writer(f);writer.writerow(("start_monotonic_ns","duration_ns","bytes"))
                deadline=time.monotonic()
                while not self.halt.is_set():
                    start=time.monotonic_ns();body=get(self.port,"/metrics")
                    writer.writerow((start,time.monotonic_ns()-start,len(body)));self.count+=1
                    deadline=max(deadline+1/self.hz,time.monotonic());self.halt.wait(max(0,deadline-time.monotonic()))
        except Exception as err:self.error=str(err)
    def stop(self):
        self.halt.set()
        if self.thread.ident is not None:self.thread.join(2)
        if self.thread.is_alive():raise RuntimeError("scraper did not stop")
    def snapshot(self):
        self.stop()
        if self.error or not self.count:raise RuntimeError(f"incomplete scrapes: {self.error}")
        (self.out/"final-metrics.prom").write_text(get(self.port,"/metrics"))
        (self.out/"final-health.json").write_text(get(self.port,"/healthz"))


def key(name,**labels):
    return name,tuple(sorted((k,str(v)) for k,v in labels.items()))


def parse_prom(text):
    result={}
    for line in text.splitlines():
        if not line or line.startswith("#"):continue
        m=re.fullmatch(r'(vlg_[a-z_]+)(?:\{([^{}]*)\})? ([^ ]+)',line)
        if not m:raise ValueError(f"invalid metric: {line!r}")
        labels={}
        for piece in (m[2] or "").split(",") if m[2] else ():
            pair=re.fullmatch(r'([a-z_]+)="([^"\\]*)"',piece)
            if not pair or pair[1] in labels:raise ValueError("invalid/duplicate label")
            labels[pair[1]]=pair[2]
        k=key(m[1],**labels)
        if k in result:raise ValueError(f"duplicate series: {k}")
        value=Decimal(m[3])
        if not value.is_finite() or value<0:raise ValueError("invalid registry value")
        result[k]=value
    return result


def verify(out):
    out=Path(out);routes=json.loads((out/"routes.json").read_text())["routes"]
    health=json.loads((out/"final-health.json").read_text())["routes"]
    if len({h["route"] for h in health})!=len(health) or {h["route"] for h in health}!={r["route_id"] for r in routes}:
        raise ValueError("missing/duplicate final health route")
    actual=parse_prom((out/"final-metrics.prom").read_text());expected=Counter()
    expected[key("vlg_audit_dropped_total")]=0
    for r in routes:
        route=r["route_id"]
        for s in r["sources"]:
            source=s["source_id"]
            for n in ("received","forwarded"):expected[key("vlg_"+n+"_total",route=route,source=source)]=0
            for why in REJECT:expected[key("vlg_rejected_total",route=route,source=source,reason=why)]=0
        for o in OUTCOMES:expected[key("vlg_outcome_total",route=route,outcome=o)]=0
        for why in SWITCH:expected[key("vlg_failover_total",route=route,reason=why)]=0
        for b in BOUNDS:expected[key("vlg_sample_age_seconds_bucket",route=route,le=b)]=0
        for n in ("sum","count"):expected[key("vlg_sample_age_seconds_"+n,route=route)]=0
    for h in health:expected[key("vlg_active_source",route=h["route"])]=h["active_source"]
    bins=[None if b=="+Inf" else int(Decimal(b)*10**9) for b in BOUNDS]
    for r in rows(out/"gateway.routed.csv"):
        route=r["route"];source=r["source"];why=r["outcome"]
        if r["kind"]=="receive":
            expected[key("vlg_received_total",route=route,source=source)]+=1
            if why!="accepted":expected[key("vlg_rejected_total",route=route,source=source,reason=why)]+=1
        elif r["kind"]=="terminal":
            if why!="forwarded":expected[key("vlg_outcome_total",route=route,outcome=why)]+=1;continue
            expected[key("vlg_forwarded_total",route=route,source=source)]+=1
            ns=max(0,r["at_ns"]-r["captured_ns"])
            expected[key("vlg_sample_age_seconds_count",route=route)]+=1
            expected[key("vlg_sample_age_seconds_sum",route=route)]+=Decimal(ns)/10**9
            for bound,maximum in zip(BOUNDS,bins):
                if maximum is None or ns<=maximum:expected[key("vlg_sample_age_seconds_bucket",route=route,le=bound)]+=1
        elif r["kind"]=="transition" and r["previous_source"] and r["active_source"]:
            expected[key("vlg_failover_total",route=route,reason=why if why in SWITCH else "other")]+=1
    differences=[(str(k),str(expected.get(k)),str(actual.get(k))) for k in set(actual)|set(expected) if expected.get(k)!=actual.get(k)]
    if differences:raise ValueError(f"online/offline mismatch: {differences[:5]}")
    with (out/"scrapes.csv").open() as f:samples=list(csv.DictReader(f))
    if not samples:raise ValueError("empty scrape window")
    duration_ms=sorted(int(s["duration_ns"])/1e6 for s in samples)
    return {"matched_series":len(actual),"samples":len(samples),"max_scrape_ms":duration_ms[-1],
            "p99_scrape_ms":duration_ms[(99*len(samples)+99)//100-1],"audit_dropped":0}
