# Routed failure recovery on a single host

This rig starts separate Linux processes for the synthetic primary, backup, gateway, DDS consumer, and local vSomeIP routing manager. The router outlives either provider. It does **not** establish physical GNSS, ARM deployment, cross-machine timing or hardware failover.

```sh
source /opt/ros/humble/setup.bash
python3 tools/routed_run.py --bin-dir build --experiment kill --policy single --duration 1.5 --out /tmp/vlg-single
python3 tools/routed_run.py --bin-dir build --experiment kill --policy dual --duration 1.5 --out /tmp/vlg-dual
python3 tools/routed_run.py --bin-dir build --experiment flap --policy immediate --duration 4.5 --out /tmp/vlg-immediate
python3 tools/routed_run.py --bin-dir build --experiment flap --policy hysteresis --duration 4.5 --out /tmp/vlg-hysteresis
```

Each output must be a new directory. In the kill arm, the supervisor waits for a flushed active-sending marker, verifies the process is still its child, sends SIGKILL and records its exit status. Freeze preserves the acquisition timestamp and identity. The dual arm deliberately uses primary epoch 8 and backup epoch 1. The consumer checks the gateway output identity, **not** the source epoch.

The two ledgers separate receive decisions, terminal outcomes, state transitions, deliveries and actual uses. Recompute independently without rerunning the transport:

```sh
python3 -c 'from pathlib import Path; from tools.routed_run import summarize; import sys; r=summarize(Path(sys.argv[1])); print(r); sys.exit(bool(r["errors"]))' /tmp/vlg-dual
```

**Local observation (one run per arm, not a performance guarantee).** With 50 Hz synthetic sources and a 200 ms TTL, active primary kill to first accepted backup use was 185.735 ms, while last valid primary capture to detection was 201.066 ms. The signal was issued between samples; the second interval need not be shorter than the first. In the single-source arm, no recovery was observed before the end of its 1,525.941 ms post-output window. Across five scripted primary freeze bursts, immediate restoration switched back to primary four times before the stable period; the hysteresis policy switched back early zero times. All six acceptance runs (kill A/B, unstable-recovery A/B, silence, freeze) had zero unmatched terminal outcomes.

The arbiter detects expiry and chooses the new source in the same evaluation step; decision-to-switch is recorded as the same event, **not** a measured CPU execution time. Independent summaries retain raw monotonic timestamps and binary hashes. In a no-recovery arm, return `null` rather than inventing a recovery latency. The unobserved tail after the last output is right-censored and reported separately.

### Fault matrix

| Case | Source of evidence |
|---|---|
| Primary repeats the same original sample; primary goes silent; active primary killed | Real `--fault freeze/silence/kill` traces |
| Repeated short-lived primary recoveries | Real `--experiment flap`, stable versus immediate restoration |
| Both origins use epoch 1 | Real `--matrix equal_epoch` |
| Backup starts with epoch 1 after primary epoch 8 | Default dual kill case; consumer rejects no sample as an older epoch |
| Primary and backup both stop; standby expired before primary dies | Real `--matrix both_down/expired_backup`; assert no publication after no-valid-source transition |
| Old primary sample still in its mailbox at switch | Deterministic `vlg_failover_engine_test` using an injected clock and a deliberately undrained slot. Additionally, `tests/pending_slot_test.py` injects a test-only scheduler latch into the real middleware adapters. FIFO and isolated modes must retire that slot and deliver the backup. This is not a claim about the timing of an arbitrary uninstrumented run. |
| Emergency restore before minimum hold | Real `--matrix emergency`: suspend primary, let backup take over, resume primary, then stop backup; assert the actual `backup_failed` transition |
