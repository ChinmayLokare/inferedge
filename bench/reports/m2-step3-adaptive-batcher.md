# M2 step 3 (`m2-adaptive-batcher`): adaptive batching, and what the numbers said

## 1. Capacity after the thread fix (admission input)

`bench/sweep.py` on step 2 (`c0cc45f`), admission lifted (`ADMISSION_LIMIT=1000`), 2026-12-29 20:17 to 20:34.

| Sweep | Rates | Result |
|---|---|---|
| `c0cc45f-sweep-r1` | 10 to 100 | every rate passed (p95 ≤ 71 ms): capacity 99.9 |
| `c0cc45f-sweep-r2` | 10 to 100 | every rate passed (p95 ≤ 83 ms): capacity 99.9 |
| `c0cc45f-sweep-r3` | 10 to 100 | 60 RPS p95 3,394 ms (one blip), so capacity 49.9 by the rule |
| `c0cc45f-sweep-r4` to `r6` | 100 to 160 | 120 RPS p95 210 to 281 ms in all three; peak 120 to 133 succeeded/s |

**Capacity 99.9 RPS** (median of r1 to r3) against 15.0 before the fix; above 100 RPS the p95 crosses 200 ms. Interactive admission limit: ceil(99.9 x 0.2) = **20 texts** (was 4).

## 2. The best fixed wait, and the design's adaptive rule

Build `661633b` (limit 20), batching only (`BENCH_MODES=batching`), 6 settings alternating, 3 runs each, 2026-12-29 20:39 to 21:11. Each cell: median [min to max].

| Setting | RPS | p95 ms (successes) | p95 ms (all) | error rate | successful RPS | avg batch |
|---|---|---|---|---|---|---|
| wait0 | 10 | 42 [29 to 81] | 42 [29 to 81] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.03 to 1.04] |
| wait0 | 50 | 39 [38 to 45] | 39 [38 to 45] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.09 [1.08 to 1.09] |
| wait0 | 100 | 235 [219 to 250] | 233 [217 to 262] | 9.1% [3.5% to 14.1%] | 90.5 [85.1 to 96.2] | 8.68 [4.46 to 8.80] |
| wait2 | 10 | 43 [30 to 43] | 43 [30 to 43] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.03 to 1.04] |
| wait2 | 50 | 65 [39 to 454] | 65 [39 to 504] | 0.0% [0.0% to 47.4%] | 50.0 [25.6 to 50.0] | 1.23 [1.19 to 2.01] |
| wait2 | 100 | 266 [251 to 474] | 267 [247 to 1614] | 17.7% [13.4% to 47.0%] | 80.5 [52.8 to 86.2] | 9.16 [6.36 to 9.22] |
| wait5 | 10 | 39 [39 to 45] | 39 [39 to 45] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] |
| wait5 | 50 | 165 [44 to 341] | 177 [44 to 386] | 1.0% [0.0% to 4.3%] | 49.5 [47.8 to 50.0] | 1.36 [1.33 to 1.83] |
| wait5 | 100 | 254 [218 to 280] | 249 [217 to 280] | 14.1% [3.6% to 20.6%] | 85.5 [78.8 to 95.7] | 9.12 [7.27 to 9.47] |
| wait10 | 10 | 51 [39 to 92] | 51 [39 to 92] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] |
| wait10 | 50 | 295 [88 to 494] | 504 [88 to 509] | 10.3% [0.0% to 72.5%] | 44.9 [13.4 to 50.0] | 2.05 [1.87 to 8.21] |
| wait10 | 100 | 309 [255 to 500] | 308 [252 to 552] | 20.5% [16.2% to 96.3%] | 78.6 [3.5 to 83.1] | 9.59 [8.85 to 9.74] |
| wait20 | 10 | 61 [60 to 130] | 61 [60 to 130] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.05] |
| wait20 | 50 | 121 [119 to 465] | 121 [119 to 514] | 0.0% [0.0% to 32.9%] | 49.9 [33.5 to 50.0] | 2.67 [2.62 to 4.30] |
| wait20 | 100 | 309 [268 to 487] | 296 [261 to 504] | 21.5% [20.6% to 80.4%] | 77.8 [19.5 to 79.0] | 10.48 [9.66 to 10.65] |
| adaptive20 | 10 | 40 [27 to 53] | 40 [27 to 53] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.03 to 1.03] |
| adaptive20 | 50 | 85 [81 to 86] | 85 [81 to 86] | 0.0% [0.0% to 0.0%] | 49.9 [49.9 to 50.0] | 2.02 [1.94 to 2.09] |
| adaptive20 | 100 | 411 [250 to 433] | 502 [248 to 542] | 42.9% [13.4% to 43.2%] | 56.5 [55.5 to 86.2] | 9.77 [9.76 to 9.81] |

- **Best fixed wait: 0 ms** at every load: lowest p95 at 50 RPS (39 ms) and most successful requests at 100 RPS (90.5 per second).
- **The design's rule (wait whenever another arrival is expected, cap 20 ms) failed the gate:** 50 RPS p95 85 [81 to 86] ms against 39 [38 to 45]; 100 RPS 56.5 successful per second against 90.5. Waiting leaves the worker idle, and under load batches form on their own (8.7 texts at 100 RPS with no wait). See M2 Problem 2.

## 3. Revised rule: wait only when the worker is nearly saturated

Build `84c19df` (the rule also requires the worker to have been busy at least 80% of the last second), against 0 ms, batching only, 3 runs each, 2026-12-29 21:12 to 21:23.

| Setting | RPS | p95 ms (successes) | p95 ms (all) | error rate | successful RPS | avg batch |
|---|---|---|---|---|---|---|
| wait0 | 10 | 64 [39 to 79] | 64 [39 to 79] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.03 to 1.04] |
| wait0 | 50 | 223 [44 to 230] | 238 [44 to 375] | 1.1% [0.0% to 5.7%] | 49.5 [47.2 to 50.0] | 1.19 [1.09 to 1.36] |
| wait0 | 100 | 323 [242 to 396] | 338 [236 to 432] | 18.3% [10.2% to 29.8%] | 81.4 [69.8 to 89.4] | 8.70 [7.29 to 8.77] |
| adaptive20 | 10 | 54 [42 to 60] | 54 [42 to 60] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.03 to 1.03] |
| adaptive20 | 50 | 131 [76 to 164] | 131 [76 to 203] | 0.0% [0.0% to 2.6%] | 50.0 [48.7 to 50.0] | 1.23 [1.17 to 1.25] |
| adaptive20 | 100 | 336 [307 to 345] | 328 [288 to 349] | 29.9% [24.1% to 30.0%] | 69.7 [69.5 to 75.4] | 9.95 [9.69 to 10.00] |

- **Matches 0 ms within the ranges at every load** (formally passes the gate), but doesn't beat it, and at 100 RPS its median is 14% lower (69.7 against 81.4 per second), because it waits exactly when the worker is saturated.
- **Why waiting can't win here:** with one inference thread the cost per text flattens to about 3.8 ms from a batch of 5 (`models/batch_table.yaml`); natural batches under load are already about 9.
- **Decision (ADR-0011):** default `BATCH_POLICY=fixed`, `MAX_WAIT_MS=0`; the adaptive policy stays as an option for heavier models; step 4 (feedback controller) dropped, open question 1 re-tested with the reranker in step 6.

## 4. Step 3 against step 2, end to end

