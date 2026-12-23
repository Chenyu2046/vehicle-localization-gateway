# Exporter follow-up: measurement plan

The first five pairs under real data load measured +1.167 ms, but a later complete qualification measured +2.293 ms vs our +2 ms paired-median margin. We retain both; this is not evidence of guaranteed zero overhead.

Before changing or re-running the exporter, fix the follow-up protocol: same Linux runtime and two-CPU affinity (CPU 2,3), 50 Hz critical / 4,000 Hz telemetry, same route/queue config and binary hashes across arms. Use **8 alternating off/on vs on/off pairs, 6 seconds per measured arm**, 20 local scrapes/s when on; no discarded or selectively repeated pairs. Keep the +2 ms margin, log all individual deltas, and require every final series to match raw CSV. A run that fails integrity stays labeled invalid, not a performance win.

A separate microbenchmark times only Prometheus text rendering with two configured routes and fixed counts: 150 warmup renderings, 12,000 measured renderings per trial, pin one CPU, 8 alternating before/after pairs. Number of output bytes and the full text at the same counts must remain identical. Faster rendering is not by itself proof of a data-plane latency gain.

## Observations from the predeclared follow-up

The precomputation moves fixed label and series formatting out of each scrape; hot-path updates are still route/source atomics. Before and after produced identical text (4,108 bytes at the chosen fixed counts, SHA-256 `14ce9fc8fb4ca8b2c9b11a5dda68bbef9757c72163861a612ba715612d97b794`). Each renderer trial emitted 49,912,200 bytes including warmup. The median render time in eight trials was **9.283 µs before / 1.808 µs after**; the median paired ratio was **5.43×**. This measures formatting, **not** frame processing.

For the gateway-level test, all eight off/on pairs were retained. There were 1,131 actual HTTP scrapes; the final counters and all histogram buckets for each enabled arm reconciled against raw CSV. Paired change in critical dispatch-age P99 (enabled − disabled, milliseconds; negative is better):

| Pair | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Δ ms | +3.691 | +32.551 | +8.597 | +2.802 | −14.733 | +3.724 | −14.695 | +69.344 |

The paired median was **+3.707 ms**: the unchanged +2 ms margin **was not met**. Faster response generation did not establish that enabling the exporter is free. In pair 8, the enabled arm's actual rank-P99 frame was 72.796 ms old at dispatch: 72.781 ms elapsed **before the ingress callback**, 0.004 ms from callback to gate decision, 0.011 ms from decision to dispatch. These three times belong to one sample; do not sum stage percentiles. The first segment includes the source, transport and OS scheduling. It does not identify a specific cause or prove that the exporter had no effect. The dispatch timestamp is taken on the gateway scheduling tick, not when DDS delivery or application use completes.

Reproduce the measured decomposition from an eight-pair folder (ordinary Python only):

```sh
python3 tools/metrics_benchmark.py --check-only --out exporter-eight --repeats 8 --margin-ms 2
python3 tools/latency_segments.py exporter-eight
```

The exporter is disabled by default. Use a measured workload and a real device before promising a latency SLA; a zero drop counter is a data-integrity check, not a scheduling guarantee.
