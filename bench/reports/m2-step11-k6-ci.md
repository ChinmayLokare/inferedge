# M2 step 11: k6 smoke load test in CI

Branch `m2-k6-ci`, 2026-12-31.

## What runs

- [bench/k6/smoke.js](../k6/smoke.js): k6 2.4.0 (image `grafana/k6:2.4.0`),
  20 RPS constant arrival rate for 30 s on `POST /v1/embed`, a unique text
  per request (every request reaches the worker), plus the running example
  once in `setup`.
- **Thresholds:** p95 of `/v1/embed` under 200 ms (the latency SLO), under 1%
  failed requests, over 99% of checks passing (status 200 and one
  384-dimension embedding). 20 RPS is a fifth of one worker's measured
  capacity, so a broken threshold means a regression, not overload.
- `make smoke` runs it against the Compose stack; CI's new `smoke` job
  exports the two ONNX models with their parity gates (`make model-embed`),
  starts Redis, the worker and the gateway with tracing off, waits for an
  embedding, and runs `make smoke`. k6 exits non-zero when a threshold
  breaks, which fails the job.

## Local check that the gate can fail

Compose on the development machine (commit `cd98fad` images, k3d stopped,
626 MB free at the end). Outputs: [pass.txt](2026-12-31-k6-smoke/pass.txt),
[fail-max-wait-500.txt](2026-12-31-k6-smoke/fail-max-wait-500.txt).

| Worker | p95 (embed) | Failed | Checks | Exit |
|---|---|---|---|---|
| normal settings | 38.0 ms | 0% (0 of 602) | 100% | 0 |
| `MAX_WAIT_MS=500` (the running-example incident) | 505 ms | 26.1% (157 of 602) | 73.9% | non-zero (all three thresholds broken) |

The CI run on GitHub is recorded in the M2 interview doc.
