# M1 step 3 (`m1-cache-key`): before and after

**Change:** cache key `cache:{model}:{version}:{hash}` with the model and version reported by the worker, float32 values (1,536 bytes instead of 8,075 bytes of JSON for the running example), worker output cast to float32. Commit `dd347ba`.

**Method: alternating runs (A/B).** Step 1 (`47eb84a`) and step 3 (`dd347ba`) images were deployed in turn on the same cluster, 3 runs each, in the order step 1, step 3, step 1, step 3, step 1, step 3 (2026-12-28, 12:55 to 13:27). Both arms therefore saw the same machine state. Runs used the current harness (`41bd8c7`) with `BENCH_DEPLOYED_COMMIT` naming the deployed commit; each `machine.txt` records free host memory at start and end. Each cell: median [min to max].

## Step 1 (`47eb84a`), re-run alternating

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 14 [14 to 87] | 87 [43 to 103] | 87 [43 to 103] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1974 [1797 to 2550] | 3255 [3112 to 4212] | 10014 [10013 to 10043] | 43.3% [41.2% to 46.2%] | 22.2 [21.6 to 22.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 1899 [1594 to 2233] | 3124 [2527 to 3333] | 10014 [10014 to 10016] | 70.8% [69.3% to 71.2%] | 21.7 [21.3 to 22.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [25 to 33] | 102 [89 to 111] | 102 [89 to 111] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 5237 [4745 to 5871] | 8526 [7307 to 9559] | 8526 [7307 to 10011] | 0.0% [0.0% to 53.0%] | 34.8 [15.7 to 36.9] | 14.27 [14.07 to 15.49] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5595 [5252 to 5601] | 9707 [9638 to 9805] | 10013 [10007 to 10014] | 75.0% [74.3% to 77.5%] | 16.6 [15.0 to 17.3] | 14.76 [14.71 to 15.20] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 5 [5 to 7] | 85 [60 to 91] | 85 [60 to 91] | 0.0% [0.0% to 0.0%] | 49.9 [49.8 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Step 3 (`dd347ba`), alternating

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 29 [24 to 42] | 103 [56 to 1943] | 103 [56 to 1943] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 2068 [1808 to 2166] | 3236 [2901 to 3389] | 10014 [10012 to 10014] | 43.3% [42.5% to 43.6%] | 21.9 [21.7 to 23.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 1887 [1810 to 1922] | 2994 [2709 to 3491] | 10039 [10013 to 10300] | 72.1% [71.9% to 72.9%] | 20.7 [20.3 to 21.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 29 [24 to 37] | 79 [68 to 100] | 79 [68 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.00 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 4350 [1702 to 4683] | 7448 [3945 to 7831] | 7448 [3945 to 7831] | 0.0% [0.0% to 0.0%] | 36.3 [35.6 to 42.0] | 14.07 [12.35 to 14.64] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5373 [4706 to 6071] | 9582 [9438 to 9651] | 10012 [10009 to 10013] | 76.1% [74.5% to 76.4%] | 15.9 [15.8 to 17.0] | 14.89 [14.63 to 15.01] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 4 [3 to 7] | 87 [56 to 132] | 87 [56 to 132] | 0.0% [0.0% to 0.0%] | 49.9 [49.8 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Result: no measurable change

Every row's ranges overlap. The step was not expected to change latency: a hit decodes 1,536 bytes instead of parsing 8 KB of JSON, which is small next to the network and Redis round trip.

| Load | Setup | Step 1 | Step 3 |
|---|---|---|---|
| 50 | batching, achieved RPS | 34.8 [15.7 to 36.9] | 36.3 [35.6 to 42.0] |
| 50 | batching, failed | 0% [0% to 53%] | 0% in all 3 runs |
| 100 | batching, failed | 75.0% [74.3% to 77.5%] | 76.1% [74.5% to 76.4%] |
| 50 | cache workload, p95 | 85 [60 to 91] ms | 87 [56 to 132] ms |

- One step-1 run (r2) collapsed at 50 RPS with batching (53% failed). Free memory fell from 825 MB at its start to 434 MB at its end, with 21,614 pages/s. The 50 RPS point stays sensitive to machine state, as in the M0 baseline.
- The cache workload's p95 for step 1, re-run today, is 85 [60 to 91] ms, close to step 1's first measurement (82). The baseline's 71 was not re-run, so M1 Problem 3 stays open.

## Discarded: the first step-3 runs (2026-12-27, `2026-12-27-dd347ba-r1..r3`)

Kept for the record, not used. They ran on their own (not alternating) while the host had about 245 MB of memory free and about 25,000 pages/s of paging (measured by hand right after; the harness didn't record memory yet). Everything was slower, including 10 RPS: batching at 50 RPS achieved 21.3 [11.5 to 22.5] RPS with 36% failed. The alternating re-run above, on a machine with 589 to 874 MB free at the start of each run, shows the code was not the cause.
