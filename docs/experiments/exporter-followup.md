# Exporter follow-up: measurement plan

The first five pairs under real data load measured +1.167 ms, but a later complete qualification measured +2.293 ms vs our +2 ms paired-median margin. We retain both; this is not evidence of guaranteed zero overhead.

Before changing or re-running the exporter, fix the follow-up protocol: same Linux runtime and two-CPU affinity (CPU 2,3), 50 Hz critical / 4,000 Hz telemetry, same route/queue config and binary hashes across arms. Use **8 alternating off/on vs on/off pairs, 6 seconds per measured arm**, 20 local scrapes/s when on; no discarded or selectively repeated pairs. Keep the +2 ms margin, log all individual deltas, and require every final series to match raw CSV. A run that fails integrity stays labeled invalid, not a performance win.

A separate microbenchmark times only Prometheus text rendering with two configured routes and fixed counts: 150 warmup renderings, 12,000 measured renderings per trial, pin one CPU, 8 alternating before/after pairs. Number of output bytes and the full text at the same counts must remain identical. Faster rendering is not by itself proof of a data-plane latency gain.
