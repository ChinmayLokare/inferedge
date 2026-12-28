# ADR-0009: Benchmarks use repeat runs, a median and a range

**Status:** Accepted (2026-12-27, M0)

## Context

Two identical v1 runs (same commit and machine, minutes apart) gave p95 of 3106 ms and 8046 ms at 50 RPS with batching. Across 5 runs, achieved throughput ranged from 8.1 to 43.5 RPS. A run also inherited the backlog of the run before it, and v1's percentiles left out failed requests.

## Decision

- Every benchmark setting runs at least 3 times. `bench/aggregate.py` reports the median and the min-to-max range.
- A change counts as an improvement only when its range clears the baseline's range.
- Before each run, the harness waits until the worker answers fresh requests quickly again (`wait_until_drained`).
- Every run reports the error rate, failures by kind, and a p95 over all requests alongside the success-only percentiles.
- Each run is saved to `bench/reports/<date>-<commit>-r<n>/` with `machine.txt`, and committed.

## Consequences

- A before-and-after comparison costs about 15 minutes of machine time per side, and the machine must stay idle while it runs.
- Small improvements at 50 RPS can't be shown until M1 removes the instability, which is acceptable: claiming them would be noise.
- The v1 README numbers (one run each) are kept only as history in `bench/reports/v1-historical/`.
