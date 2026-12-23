"""Offline verifier for routed ledgers. Does not trust counts computed by the live process."""
import csv
from collections import Counter, defaultdict
from pathlib import Path

TERMINAL = {"forwarded", "superseded", "expired_in_queue", "standby_discarded",
            "rate_limited_discarded", "position_inconsistent", "shutdown_discarded", "publish_failed"}
COLUMNS = "kind at_ns route source origin_epoch origin_seq captured_ns gateway_epoch out_seq arrival_ns decision_ns outcome previous_source active_source".split()
NUMERIC = set(COLUMNS) - {"kind", "outcome"}


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            raise ValueError(f"{path}: missing or incorrect routed CSV header")
        for line, row in enumerate(reader, 2):
            if None in row or any(not row[k].isascii() or not row[k].isdecimal() for k in NUMERIC):
                raise ValueError(f"{path}:{line}: malformed columns")
            yield {k: int(v) if k in NUMERIC else v for k, v in row.items()}


def identity(r):
    return tuple(r[k] for k in ("route", "source", "origin_epoch", "origin_seq", "captured_ns"))


def output_id(r):
    return (r["route"], r["gateway_epoch"], r["out_seq"])


def percentile(data, p):
    import math
    return sorted(data)[max(0, math.ceil(p * len(data))-1)] if data else None


class ActiveSourceLedger:
    """Fold actual transition events into per-route activity without assuming a
    primary's source id or relying on a count of transitions."""
    def __init__(self, ha_sources):
        self.allowed={int(k):set(v) for k,v in ha_sources.items()}
        self.active={k:0 for k in self.allowed}
    def check(self, row):
        route=row["route"]
        if route not in self.active:return
        if row["kind"]=="transition":
            old,new=row["previous_source"],row["active_source"]
            if old!=self.active[route] or old==new or new and new not in self.allowed[route]:
                raise ValueError(f"route {route}: broken active-source chain {old}->{new}")
            self.active[route]=new
        elif row["kind"]=="terminal" and row["outcome"]=="forwarded":
            if not self.active[route] or self.active[route]!=row["source"]:
                raise ValueError(f"route {route}: forwarded inactive source {row['source']} while active={self.active[route]}")


def audit_routes(gateway, consumers, deadlines_ms, ha_sources=None):
    """Check every identity, not only the aggregate sum. Deadlines are per route."""
    active=ActiveSourceLedger(ha_sources or {})
    accepted, terminal = Counter(), Counter()
    outcomes, published, last = defaultdict(Counter), {}, {}
    ages, rejects, route_receives = defaultdict(list), defaultdict(Counter), Counter()
    transitions, used, errors = [], {}, []
    for r in rows(gateway):
        try:active.check(r)
        except ValueError as e:errors.append(str(e))
        key, route, at = identity(r), r["route"], r["at_ns"]
        if route not in deadlines_ms: errors.append(f"unknown route {route}"); continue
        if r["kind"] == "transition":
            transitions.append(r); continue
        if r["kind"] == "receive":
            route_receives[route] += 1
            if not (r["arrival_ns"] <= r["decision_ns"] == at):
                errors.append(f"arrival/decision clock order: {key}")
            if r["outcome"] == "accepted": accepted[key] += 1
            else: rejects[route][r["outcome"]] += 1
        elif r["kind"] == "terminal":
            terminal[key] += 1
            outcome = r["outcome"]
            outcomes[route][outcome] += 1
            if outcome not in TERMINAL or terminal[key] > accepted[key]:
                errors.append(f"unmatched terminal {outcome}: {key}")
            if outcome == "forwarded":
                oid = output_id(r)
                prev = last.get(route)
                if oid in published or (prev and (oid[1:] <= prev[:2] or r["captured_ns"] < prev[2])):
                    errors.append(f"output regression: {oid}")
                age = at - r["captured_ns"]
                if not 0 <= age < deadlines_ms[route]*1_000_000: errors.append(f"stale publish: {oid}")
                published[oid] = key
                last[route] = (*oid[1:], r["captured_ns"])
                ages[route].append(age)
        else: errors.append(f"unexpected gateway kind: {r['kind']}")
    delta = accepted.copy()
    delta.subtract(terminal)
    if not accepted: errors.append("no admitted samples")
    if any(n > 1 for n in accepted.values()): errors.append("duplicate accepted identity")
    for name, path in consumers.items():
        seen = Counter()
        uses, delivery, counts = [], Counter(), Counter()
        for r in rows(path):
            oid, key = output_id(r), identity(r)
            if published.get(oid) != key: errors.append(f"{name}: unpublished identity {oid}"); continue
            if r["kind"] == "delivery":
                delivery[oid] += 1
                continue
            if r["kind"] != "use":
                errors.append(f"{name}: unexpected kind {r['kind']}"); continue
            seen[oid] += 1; counts[r["outcome"]] += 1
            if r["outcome"] == "accepted":
                age = r["at_ns"] - r["captured_ns"]
                if not 0 <= age < deadlines_ms[oid[0]]*1_000_000: errors.append(f"{name}: stale use {oid}")
                uses.append(r)
        if not uses: errors.append(f"{name}: zero accepted uses")
        if delivery != seen or any(n != 1 for n in seen.values()): errors.append(f"{name}: unmatched uses/delivery")
        used[name] = {"counts": dict(counts), "accepted_per_route": dict(Counter(r["route"] for r in uses))}
    out = {}
    for route in deadlines_ms:
        if not route_receives[route]: errors.append(f"route {route} never observed")
        unmatched = sum(abs(n) for k,n in delta.items() if k[0]==route)
        if unmatched: errors.append(f"route {route}: {unmatched} unaccounted outcomes")
        out[str(route)] = {"received":route_receives[route],"accepted":sum(n for k,n in accepted.items() if k[0]==route),
                           "terminal":dict(outcomes[route]),"rejected":dict(rejects[route]),
                           "unaccounted_outcomes":unmatched,"publish_age_p99_ns":percentile(ages[route],0.99)}
    return {"routes":out,"consumers":used,"transitions":transitions,"error_count":len(errors),"errors":errors[:100]}



def source_attempts(confirmed_path, journal_path, killed, pending):
    """Yield (identity, confirmed). Only SIGKILL may leave ONE final pre-publish
    intent unmatched, and it must follow the exact sequence of confirmations."""
    def records(stream,kind):
        for r in csv.DictReader(stream):
            if r["kind"]!=kind:raise ValueError("unexpected sender record type")
            yield (int(r["epoch"]),int(r["sequence"]),int(r["captured_ns"]),int(r["at_ns"]),r["stage" if kind=="offer" else "scenario"],r["decision"])
    with Path(confirmed_path).open(newline="") as stream:
        confirmations=records(stream,"send")
        if journal_path is None:
            for record in confirmations:yield record[:3],True
            return
        with Path(journal_path).open(newline="") as ji:
            intents=records(ji,"offer")
            for record in confirmations:
                if next(intents,None)!=record:raise ValueError("confirmation does not match a prior offered record")
                yield record[:3],True
            last=next(intents,None)
            if last is None:return
            if not killed or next(intents,None) is not None:
                raise ValueError("unresolved offers are not one terminal SIGKILL boundary")
            pending.append(last[:3]);yield last[:3],False


def compare_senders(gateway,sources,journals=None,killed=()):
    """Conserve every observed identity against confirmed sends or one independently
    journaled in-flight SIGKILL boundary. Never silently invent a confirmation."""
    sends,offered,seen=Counter(),Counter(),Counter();journals=journals or {};pending={}
    for (route,source),path in sources.items():
        tag=(route,source);pending[tag]=[]
        for origin,confirmed in source_attempts(path,journals.get(tag),tag in killed,pending[tag]):
            key=(route,source,*origin);offered[key]+=1
            if confirmed:sends[key]+=1
    for r in rows(gateway):
        if r["kind"]=="receive":seen[identity(r)]+=1
    extra=seen-offered
    summary={}
    for route,source in sources:
        tag=(route,source)
        def total(count):return sum(n for k,n in count.items() if k[:2]==tag)
        rec={"sent":total(sends),"observed":total(seen),"sent_not_observed":total(sends-seen),"unmatched_receives":total(extra)}
        if tag in journals:
            rec.update(journaled_attempts=total(offered),attempts_without_confirmation=len(pending[tag]),
                       observed_without_sender_confirmation=total((seen&offered)-sends))
        summary[f"{route}:{source}"]=rec
    return summary,sum(extra.values())
