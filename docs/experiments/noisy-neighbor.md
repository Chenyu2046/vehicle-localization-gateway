# Noisy-neighbor scheduler experiment

Question: does per-route latest-only buffering protect a 50 Hz localization route from a bursty neighboring route better than one bounded FIFO? The two arms use the **same binaries and settings other than scheduling mode**. They test different contracts: a shared FIFO can preserve more individual packets, whereas isolated mailboxes prefer newer packets per route and a bounded critical-priority burst.

## Reproduce or independently check

```sh
python3 tools/benchmark.py --axis noisy-neighbor --bin-dir build --out /tmp/neighbor-4k --telemetry-hz 4000 --duration 2 --repeats 5
python3 tools/benchmark.py --axis noisy-neighbor --check-only --out /tmp/neighbor-4k --repeats 5
```

The warm-up is ten frames per source. A real common monotonic start and fixed per-source counts align the measured workload; timestamps always come from actual acquisitions. Each arm offers exactly 100 measured critical frames and 2 × telemetry Hz other frames. Five paired runs alternate A→B and B→A; compare checks the actual offered identities/counts, binary fingerprints, configuration, per-origin terminal accounting and downstream uses. Transport delivery gaps, overwritten samples and TTL expirations are different metrics.

## Local synthetic observation

| Telemetry Hz | Scheduler | Core publish-age P99 (ms) | Core use-age P99 (ms) | Valid delivery | Ingress / queued expiry | Gateway CPU (% of one core) | RSS MiB |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1000 | `shared_fifo` | 6.99 | 13.89 | 100% | 0% / 0% | 29.0 | 24.5 |
| 1000 | `per_route_isolated` | 13.18 | 13.59 | 99% | 0% / 0% | 30.8 | 24.3 |
| 4000 | `shared_fifo` | 6.75 | 8.54 | 100% | 0% / 0% | 49.5 | 26.2 |
| 4000 | `per_route_isolated` | 6.85 | 9.78 | 100% | 0% / 0% | 53.7 | 26.2 |
| 8000 | `shared_fifo` | 15.93 | 16.40 | 100% | 0% / 0% | 62.0 | 32.1 |
| 8000 | `per_route_isolated` | 9.37 | 10.08 | 100% | 0% / 0% | 74.4 | 32.1 |

Rows show **medians of the five per-arm statistics**, not a pooled P99. CPU is process lifetime inclusive of discovery/drain, in units of one CPU; RSS is lifetime maximum. Use `paired_median_delta_isolated_minus_shared` in the machine-readable [result](results/local-neighbor.json) for within-pair differences: subtracting the displayed medians is not equivalent.

**Conclusion:** isolation makes buffer ownership and the critical priority policy explicit, but this run did not show a consistent latency or CPU win. For example at 8,000 Hz the per-arm publish-age medians favor isolation, yet the median *paired* difference is +1.06 ms. Do not report “P99 improved by X%” from these measurements. Results represent shared virtual CPU scheduling on one Linux host, not a physical board or a real vehicle.

The presentation is retained even when there is no performance win. To investigate scheduling jitter, repeat with controlled CPU affinity on a dedicated machine, and compare actual send/arrival traces, not only requested rates. No baseline or acceptance limit is weakened.
