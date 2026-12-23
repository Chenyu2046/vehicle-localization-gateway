"""Create a compact, replay-derived result. Never trust an existing summary JSON."""
import argparse
import json
from pathlib import Path
if __package__:
    from .qualification import replay
else:
    from qualification import replay

def compact(d):
    a=d["baseline"]["exp1-freeze"]
    h=d["ha"]; n=d["noisy"]; slow=d["baseline"]["exp5-depth"]
    fields=("fault_to_first_backup_use_ms","primary_failure_detect_ms","decision_to_first_forward_ms")
    return {"profile":d["profile"],"integrity_passed":d["integrity_passed"],"binaries_sha256":d["binaries"],
         "freeze":{"pairs":a["verified_pairs"],"trace_sha256":a["trace_sha256"],"raw_evidence_sha256":a["evidence_sha256"],
                "per_arm":{k:{m:v[m] for m in ("gateway.stale_received","gateway.stale_accepted","gateway.fresh_within_deadline","gateway.fresh_rejected_within_deadline","counts.forward","counts.fast","gateway.forward_to_fast_gap","gateway.unaccounted_slot_outcomes")} for k,v in a["totals"].items()}},
         "active_kill":{"dual":{k:h["exp2-dual"][k] for k in fields},"single_first_backup_use_ms":h["exp2-single"]["fault_to_first_backup_use_ms"],"single_observed_tail_after_last_output_ms":h["exp2-single"]["end_gap_ms"]},
         "flapping":{"early_switches_immediate":h["exp3-immediate"]["early_primary_switches"],"early_switches_hysteretic":h["exp3-hysteresis"]["early_primary_switches"]},
         "noisy_neighbor":{"arms_by_offered_hz":{k:{"pairs":v["pairs"],"medians":v["median"]} for k,v in n.items()}},
         "slow_listener":{"pairs":slow["verified_pairs"],"raw_evidence_sha256":slow["evidence_sha256"],"windows":slow["use_windows"]},
         "http_scrape":{"pairs":len(d["exporter"]["pairs"]) if isinstance(d["exporter"]["pairs"],list) else d["exporter"]["pairs"],"paired_median_dispatch_p99_delta_ms":d["exporter"]["paired_median_critical_p99_delta_ms"],
                        "predeclared_margin_ms":d["exporter"]["predeclared_absolute_margin_ms"],"margin_met":d["performance_margin_met"]}}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("capture",type=Path)
    print(json.dumps(compact(replay(p.parse_args().capture)),sort_keys=True,indent=2))


if __name__=="__main__":main()
