# v1 baseline (M0)

The "before" numbers for M1. They come from three runs of `bench/benchmark.py` on commit `53214e6`, with v1's serving code unchanged. Hardware is in each run's `machine.txt`:
- Intel i5-9300HF laptop with 8 logical CPUs and 7.9 GiB RAM
- Docker Desktop VM with 8 CPUs and 3.8 GiB
- Kubernetes v1.32.2
- worker CPU limit of 1.5 cores

Made with:

```bash
python bench/aggregate.py bench/reports/2026-12-27-53214e6-r1 bench/reports/2026-12-27-53214e6-dirty-r1 bench/reports/2026-12-27-53214e6-dirty-r2
```

Two of the folders are labelled `-dirty` because `interview/M0-baseline.md`, a tracked doc, was being edited while they ran. No code, config or manifest differed between the three runs.

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 18 [15 to 54] | 94 [57 to 100] | 94 [57 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1197 [1101 to 1253] | 9457 [8620 to 9458] | 10013 [10011 to 10015] | 53.4% [52.9% to 59.0%] | 18.9 [17.1 to 20.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 908 [892 to 1202] | 8892 [8557 to 9392] | 10014 [10013 to 10015] | 81.0% [80.2% to 81.8%] | 12.6 [12.2 to 13.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [24 to 62] | 97 [78 to 157] | 97 [78 to 157] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.00 to 1.06] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 2849 [2779 to 5077] | 9228 [9119 to 9439] | 10216 [10004 to 10441] | 45.2% [9.4% to 75.5%] | 18.3 [8.1 to 30.2] | 13.93 [12.79 to 14.74] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5893 [4561 to 6251] | 9566 [9486 to 9696] | 10012 [10010 to 10016] | 78.0% [76.4% to 80.2%] | 14.7 [13.3 to 15.7] | 14.72 [14.69 to 14.90] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 4 [4 to 4] | 71 [49 to 75] | 71 [49 to 75] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |

`p95 ms (successes)` follows v1's definition. `p95 ms (all)` counts failed requests at the time they failed, and it pins at about 10 s, which is the gateway's timeout for worker calls.

## What it shows

1. **Light load is fine.** At 10 RPS both setups have p95 under 160 ms and no errors.
2. **At 50 and 100 RPS, v1 fails requests instead of shedding load.** Without batching, 53–59% of requests fail at 50 RPS and about 81% at 100 RPS, mostly with `502` after the 10 s worker timeout. At 100 RPS, admission also returns `503`. Error counts by kind are in each `results.csv`.
3. **Batching at 50 RPS is unstable.** Across the 5 runs on 2026-12-27 (including the two earlier runs on `bbef0d5`), it delivered 43.5, 35.7, 8.1, 18.3 and 30.2 RPS, with error rates from 0% to 75.5%.
   - **Hypothesis, not yet tested:** one worker handles only a little under 50 RPS, so the queue always grows. If capacity dips early in a run, waits reach the 10 s timeout. The worker then keeps computing answers nobody is waiting for, so useful throughput collapses. Whether a run tips over depends on chance in its first seconds.
   - M1's deadlines and early rejection are meant to remove this instability.
4. **The cache workload is healthy once the worker has drained:** 68.6% hits, p50 of 4 ms.

## Use in M1

- Compare M1 against these medians **and** ranges.
- At 50 RPS the range is so wide that a single "after" run proves nothing. Use at least 3 runs and report the range.
- Runs `2026-12-27-bbef0d5-r1` and `-r2` used the harness from before the drain wait was added. Their cache-workload rows aren't comparable to the rest.
