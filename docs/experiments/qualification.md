# Architecture acceptance: collect once, replay from raw events

Use a new output directory. From the repository root on a Linux Docker host:

```sh
docker build -f deploy/Dockerfile --build-arg JOBS=2 -t vlg:local .
bash deploy/verify-architecture.sh architecture-quick quick
bash deploy/verify-architecture.sh architecture-full full
# Offline reanalysis requires only Python 3.10+, not ROS, a network or Docker.
python3 tools/qualification.py --replay --out architecture-full/run --require-margin
```

The wrapper verifies a 2-CPU / 4-GiB cgroup first, uses no host network, then launches genuine independent vSomeIP providers, receiver and ROS/Fast DDS subscribers. This is **not** a hardware-in-the-loop or cross-host clock test. A direct lab run accepts `--bin-dir` and retains its actual affinity/kernel in the plan. Affinity alone is not a 4-GiB cgroup.

| Experiment | Full profile | Ground truth |
|---|---|---|
| 1. Freeze | 5 alternate gate/passthrough pairs on the same original logical trajectory | Raw sends, accepted/rejected inputs, alert after the last valid sample, and real consumer uses |
| 2. HA | Active SIGKILL with one and two sources; silence, replay, equal epochs, expired backup, both down, emergency failback | Enumerate actual state transitions and first accepted backup use; no recovery is right-censored, not zero |
| 3. Return to primary | Immediate vs. hysteretic restoration on repeated brief recoveries | Switches before sustained recovery, plus confirmed eventual restoration |
| 4. Noisy neighbor | 5 alternate FIFO/isolated pairs at **each** of 1/4/8 kHz; critical source 50 Hz | Per-route source/ingress/terminal/use reconciliation, P99 age, expiry, delivery, process CPU/RSS |
| 5. Slow consumer | 5 alternate KeepLast(16)/KeepLast(1) pairs, identical 1 kHz x 3,000 workload | Active-send vs. drain windows reported separately |
| Exporter | 5 off/on pairs, 20 Hz scrapes, 50 Hz + 4 kHz data, absolute +2 ms paired-median publish-P99 margin declared before launch | Recompute each Prometheus series and histogram from CSV, not the gateway's summary itself |

Quick changes the number of pairs to one, the neighbor sweep to 4 kHz and the measurement windows to two seconds. It is a smoke test, not a replacement for full A/B. The console reports **two separate judgments**: data integrity and the observed performance margin. A full wrapper exits nonzero for a missed margin, preserves the raw evidence, and does not imply every single pair got faster. Do not drop unfavorable pairs.

`pending-slot/` uses the same real engine and adapters with a test-only scheduler latch (not a production runtime flag) to prove that a primary frame actually pending at handover is retired for both queue policies. `sender-inflight/` deliberately kills a test sender after a real DDS consumer has read the second frame but before the sender can log completion: two attempts, one sender confirmation, two independent actual uses. Absent or inconsistent evidence fails; neither a network send intent nor a successful DDS publish is counted as an accepted consumer use.

For a bounded same-host endurance run on an existing full-stack build:

```sh
python3 tools/soak.py --bin-dir build --out endurance --seconds 7200 --faults 6
python3 tools/soak_report.py endurance
```

It keeps one gateway process, alternates an active process kill/restart with a fresh epoch and a pause/resume, scrapes the exporter, and records liveness/RSS throughout. It checks every admitted identity against its terminal result, uses timing only from the same kernel, and will not call a run successful if even one fault has no accepted backup use and restoration. Leave sufficient disk space for unmodified CSVs. Use the optional two-container `deploy/verify-network.sh` separately to exercise the real SOME/IP-SD + TCP wire path; latencies from the two topologies are not pooled.

## Independently captured full-profile receipts

The read-only command `python3 tools/qualification_digest.py CAPTURE` reruns all raw checks before emitting a compact result. Published receipts: [first local](results/local-five-original.json), [same-host candidate](results/local-five-candidate.json) and [quota-controlled hosted candidate](results/hosted-five-candidate.json). Full hosted [workflow / artifact](https://github.com/Chenyu2046/vehicle-localization-gateway/actions/runs/51418789353/artifacts/17700650274): its 35,625,217-byte ZIP had SHA-256 `93ce359f4329d0308dfc990c6ad3b718dfe685573b329ac86ade0af044d6aa10`. Offline replay on a second machine also passed. The runner verified cgroup v2, a CPU quota of 2 and a memory cap of 4,294,967,296 bytes. Its matched exporter delta was −0.019 ms. An independent eight-pair candidate follow-up missed the +2 ms gate; full and follow-up results are not pooled.
