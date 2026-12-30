# M2 step 1 (`m2-recheck`): M1's open problems, re-measured

All on Docker Compose, 2026-12-29 18:49 to 19:41, harness `5816927`. Each cell: median [min to max] over 3 runs.

## Problem 13: capacity, re-swept on the final M1 build

`bench/sweep.py` with `ADMISSION_LIMIT=1000`, so the sweep measures the worker, not admission. Capacity = the highest rate where it and every lower rate keep p95 under 200 ms.

| Sweep | Capacity | Peak succeeded/s | Free memory start → end |
|---|---|---|---|
| `2026-12-29-775a4f0-sweep-r1` | 15.0 (20 RPS: p95 204 ms) | 57.5 | 662 → 249 MB |
| `2026-12-29-775a4f0-sweep-r2` | 30.0 (35 RPS: p95 240 ms) | 47.2 | 323 → 813 MB |
| `2026-12-29-775a4f0-sweep-r3` | 15.0 (20 RPS: p95 200 ms, 25 RPS: 430 ms) | 42.0 | 919 → 458 MB |
| **median** | **15.0** | 47.2 | |

- **Lower than M1's 19.9, not higher.** M1 guessed the limit of 4 was conservative; the M1 gate already contradicted that (admitted requests had a p95 of 228 to 291 ms, above the 200 ms target), and this sweep agrees: at the 200 ms target the worker sustains about 15 to 20 RPS.
- **No change to the limit yet:** the adaptive batcher (step 3) changes capacity, so the limit is re-derived once after it.

## Problem 16: does the lane batcher cost throughput?

Step 6 (`3420425`, r4 to r6) and step 7 (`21db81e`, r4 to r6) alternating, batching only (`BENCH_MODES=batching`).

### Step 6

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_dynamic_batching | 10 | 30 [28 to 31] | 67 [51 to 106] | 67 [51 to 106] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 104 [101 to 105] | 262 [248 to 268] | 236 [232 to 243] | 47.6% [44.8% to 48.6%] | 26.2 [25.6 to 27.6] | 2.26 [2.24 to 2.32] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 96 [95 to 108] | 255 [254 to 266] | 183 [182 to 193] | 69.6% [69.1% to 72.3%] | 30.3 [27.7 to 30.9] | 2.83 [2.78 to 2.86] | 0.0% [0.0% to 0.0%] |


### Step 7

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_dynamic_batching | 10 | 25 [25 to 25] | 107 [67 to 108] | 107 [67 to 108] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 96 [83 to 96] | 255 [194 to 264] | 208 [169 to 242] | 44.3% [35.2% to 46.2%] | 27.8 [26.8 to 32.2] | 2.33 [2.31 to 2.36] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 94 [89 to 108] | 195 [177 to 260] | 170 [147 to 186] | 67.2% [63.7% to 72.5%] | 32.8 [27.3 to 36.1] | 2.81 [2.72 to 2.84] | 0.0% [0.0% to 0.0%] |


**Closed: no cost.** This time step 7 is ahead at 50 RPS (27.8 [26.8 to 32.2] against 26.2 [25.6 to 27.6]) and 100 RPS (32.8 against 30.3), with overlapping ranges. M1's gap went the other way; between sessions it is noise.

## Problem 19: 10 RPS without batching, bisected over 8 builds

Every build from v1 to the final M1 build, alternating, `BENCH_MODES=no_batching BENCH_RATES=10`, 3 runs each.

| Build | Commit | p50 ms | p95 ms |
|---|---|---|---|
| v1 | `53214e6` (r4 to r6) | 15 [14 to 16] | 89 [82 to 93] |
| step 1 | `47eb84a` | 18 [15 to 22] | 64 [44 to 103] |
| step 3 | `dd347ba` | 13 [13 to 18] | 41 [37 to 43] |
| step 4 | `71fc7e3` | 16 [16 to 17] | 67 [51 to 99] |
| step 5 | `6a03492` (r4 to r6) | 14 [13 to 18] | 95 [57 to 99] |
| step 6 | `3420425` (r7 to r9) | 15 [12 to 16] | 98 [32 to 99] |
| step 8 | `d45187f` (r7 to r9) | 13 [13 to 15] | 95 [75 to 100] |
| final | `775a4f0` (r4 to r6) | 17 [13 to 22] | 83 [51 to 102] |

**Closed: noise, not a regression.** v1's own image gave 89 ms here against 28 ms in the M1 gate; no build is consistently worse than v1. At 10 RPS without batching the p95 is the 10th-slowest of 200 requests, and it swings between about 30 and 100 ms with the machine.
