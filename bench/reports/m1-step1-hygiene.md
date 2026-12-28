# M1 step 1 (`m1-hygiene`): before and after

**Change:** one shared gateway `http.Client` with up to 256 idle connections to the worker (v1 used Go's default of 2 idle connections per host), a 1 MiB body limit, and the worker's lifespan handler. Commit `47eb84a`; same harness, machine and settings as the baseline.

**Before:** [baseline-v1.md](baseline-v1.md) (3 runs on `53214e6`). **After:** 3 runs on `47eb84a`. Each cell is the median, with the min-to-max range in brackets.

## Before

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 18 [15 to 54] | 94 [57 to 100] | 94 [57 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1197 [1101 to 1253] | 9457 [8620 to 9458] | 10013 [10011 to 10015] | 53.4% [52.9% to 59.0%] | 18.9 [17.1 to 20.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 908 [892 to 1202] | 8892 [8557 to 9392] | 10014 [10013 to 10015] | 81.0% [80.2% to 81.8%] | 12.6 [12.2 to 13.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [24 to 62] | 97 [78 to 157] | 97 [78 to 157] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.00 to 1.06] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 2849 [2779 to 5077] | 9228 [9119 to 9439] | 10216 [10004 to 10441] | 45.2% [9.4% to 75.5%] | 18.3 [8.1 to 30.2] | 13.93 [12.79 to 14.74] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5893 [4561 to 6251] | 9566 [9486 to 9696] | 10012 [10010 to 10016] | 78.0% [76.4% to 80.2%] | 14.7 [13.3 to 15.7] | 14.72 [14.69 to 14.90] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 4 [4 to 4] | 71 [49 to 75] | 71 [49 to 75] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## After

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 31 [24 to 36] | 75 [74 to 102] | 75 [74 to 102] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1737 [1609 to 1808] | 3046 [2381 to 4520] | 10019 [10013 to 10020] | 44.1% [41.9% to 45.7%] | 21.8 [21.0 to 22.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 2116 [1709 to 2303] | 3387 [2801 to 3871] | 10014 [10013 to 10036] | 71.9% [69.7% to 72.8%] | 20.9 [20.0 to 22.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [24 to 30] | 51 [31 to 110] | 51 [31 to 110] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.05] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 3098 [2246 to 3772] | 6283 [3835 to 8125] | 6283 [3835 to 8125] | 0.0% [0.0% to 0.0%] | 38.2 [34.8 to 42.2] | 14.07 [12.82 to 14.07] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5417 [2591 to 6212] | 9568 [9307 to 10326] | 10011 [10007 to 10374] | 75.9% [73.9% to 83.0%] | 16.0 [12.2 to 17.5] | 14.74 [14.58 to 14.76] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 5 [4 to 6] | 82 [77 to 122] | 82 [77 to 122] | 0.0% [0.0% to 0.0%] | 50.0 [49.7 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## What changed (ranges that don't overlap)

| Load | Setup | Achieved RPS before → after | Failed before → after |
|---|---|---|---|
| 50 | batching | 18.3 [8.1 to 30.2] → **38.2 [34.8 to 42.2]** | 45% [9% to 76%] → **0% in all 3 runs** |
| 50 | no batching | 18.9 [17.1 to 20.4] → 21.8 [21.0 to 22.0] | 53% → 44% |
| 100 | no batching | 12.6 [12.2 to 13.4] → 20.9 [20.0 to 22.0] | 81% → 72% |

- Light load (10 RPS) didn't change beyond run-to-run noise.
- **One small regression:** the cache workload's p95 rose from 71 [49 to 75] ms to 82 [77 to 122] ms (p50 4 → 5 ms; hit rate unchanged at 68.6%). The ranges don't overlap. The cause is unknown; it's watched in the next steps' runs (M1 Problem 3).
- At 100 RPS with batching, overload is unchanged (76% failed). That is step 5's job (deadlines) and step 6's (admission).

## What this means, and what it doesn't

- **The 50 RPS collapse (M0 Problem 9) didn't happen in any of the 3 runs.** The likely reason: with only 2 idle connections kept, almost every request under load opened a new TCP connection to the worker, adding work exactly when the worker was saturated. **This is not proven yet.** The change also included the body limit and the lifespan handler, though neither should affect speed. The M0 hypothesis (abandoned work causing the collapse) isn't ruled out either; it may only take more load to trigger now.
- Step 5 (deadlines) still matters: at 100 RPS three quarters of requests fail after about 10 s.
