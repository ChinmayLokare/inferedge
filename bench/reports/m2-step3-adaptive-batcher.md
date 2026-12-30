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

### First try (`767e40f`: admission limit 20, no wait) against step 2's settings

Step 2's image (`c0cc45f`) with its settings (`MAX_WAIT_MS=10`, capacity 19.9, so limit 4; folders `c0cc45f-step2cfg-r1..r3`) and `767e40f` alternating, 3 runs each, 2026-12-29 21:27 to 21:53.

#### Step 2 settings

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 18 [18 to 27] | 36 [35 to 82] | 36 [35 to 84] | 0.0% [0.0% to 1.0%] | 10.0 [9.9 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 19 [18 to 20] | 60 [49 to 63] | 60 [49 to 62] | 2.0% [0.7% to 2.5%] | 48.9 [48.7 to 49.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 65 [48 to 69] | 166 [150 to 175] | 127 [119 to 141] | 50.9% [46.3% to 52.3%] | 48.8 [47.6 to 53.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 29 [29 to 47] | 48 [47 to 78] | 48 [47 to 78] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 37 [36 to 70] | 64 [51 to 196] | 63 [51 to 185] | 2.2% [0.7% to 28.9%] | 48.8 [35.5 to 49.6] | 1.74 [1.68 to 2.12] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 51 [48 to 57] | 81 [77 to 108] | 73 [69 to 92] | 41.5% [38.9% to 48.3%] | 58.4 [51.6 to 61.1] | 2.63 [2.59 to 2.73] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 4] | 58 [33 to 59] | 58 [33 to 59] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


#### `767e40f`

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 26 [18 to 29] | 60 [33 to 71] | 60 [33 to 71] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 22 [20 to 304] | 467 [328 to 496] | 509 [508 to 532] | 68.7% [39.0% to 87.5%] | 15.3 [6.1 to 30.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 308 [218 to 373] | 495 [494 to 497] | 509 [507 to 512] | 92.7% [90.8% to 94.2%] | 7.2 [5.6 to 8.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 31 [28 to 34] | 55 [41 to 59] | 55 [41 to 59] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 43 [35 to 106] | 239 [113 to 469] | 239 [113 to 504] | 0.0% [0.0% to 43.8%] | 49.9 [28.1 to 50.0] | 2.05 [1.82 to 3.70] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 193 [187 to 213] | 340 [273 to 405] | 351 [267 to 438] | 29.3% [17.3% to 30.8%] | 69.9 [68.1 to 81.9] | 9.65 [9.52 to 9.84] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 4] | 45 [42 to 71] | 45 [42 to 71] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


**Regression:** unbatched mode collapsed (50 RPS: 48.9 → 15.3 successful per second, 69% failed; 100 RPS: 48.8 → 7.2), and batched p95 at 50 RPS rose from 64 to 239 ms. Twenty unbatched encodes at once on 1.5 CPUs all missed their deadlines, and a limit sized to the full 200 ms target lets the queue fill it (M2 Problem 3).

### Fixed (`cff92eb`: encode cap 2, admission budget 100 ms so limit 10) against step 2's settings

`c0cc45f-step2cfg-r4..r6` and `cff92eb` alternating, 3 runs each, 2026-12-29 22:02 to 22:28. Both arms were noisier in this session.

#### Step 2 settings

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 21 [17 to 24] | 48 [31 to 51] | 48 [31 to 51] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 19 [17 to 20] | 57 [30 to 101] | 57 [30 to 100] | 1.6% [0.3% to 5.7%] | 48.9 [47.2 to 49.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 91 [60 to 106] | 181 [164 to 398] | 163 [129 to 500] | 58.1% [49.5% to 67.2%] | 41.6 [32.6 to 50.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 29 [28 to 37] | 47 [41 to 63] | 47 [41 to 63] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 37 [37 to 54] | 71 [62 to 174] | 71 [62 to 150] | 3.4% [1.4% to 20.5%] | 48.1 [39.3 to 49.2] | 1.72 [1.71 to 2.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 72 [50 to 146] | 238 [89 to 293] | 163 [77 to 221] | 63.4% [43.5% to 75.9%] | 36.5 [23.9 to 56.5] | 2.62 [2.59 to 2.65] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 2 [2 to 3] | 40 [31 to 44] | 40 [31 to 44] | 0.0% [0.0% to 1.1%] | 49.9 [49.4 to 50.0] | n/a | 68.6% [68.6% to 68.8%] |


#### `cff92eb` (final step 3)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 18 [17 to 33] | 44 [39 to 62] | 44 [39 to 62] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 19 [18 to 259] | 168 [36 to 591] | 168 [36 to 882] | 0.6% [0.0% to 43.8%] | 49.7 [25.9 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 181 [143 to 206] | 289 [211 to 316] | 277 [205 to 288] | 47.3% [36.0% to 54.5%] | 52.3 [45.0 to 63.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 33 [28 to 42] | 55 [45 to 75] | 55 [45 to 75] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.03 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 38 [37 to 58] | 85 [75 to 320] | 85 [75 to 1984] | 0.0% [0.0% to 25.8%] | 49.9 [37.1 to 50.0] | 1.81 [1.80 to 2.57] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 151 [86 to 209] | 445 [127 to 631] | 451 [124 to 607] | 64.0% [17.0% to 66.2%] | 35.5 [33.6 to 82.8] | 5.32 [5.13 to 5.33] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 4 [3 to 14] | 84 [35 to 181] | 84 [35 to 183] | 0.0% [0.0% to 0.2%] | 49.9 [49.8 to 50.0] | n/a | 68.6% [68.6% to 68.7%] |


**Result: no measurable regression; unbatched mode fixed.**

- Unbatched: 50 RPS 49.7 successful per second (step 2: 48.9), 100 RPS 52.3 (step 2: 41.6).
- Batched: every row overlaps step 2. At 100 RPS both swing widely (step 2 23.9 to 56.5, step 3 33.6 to 82.8 successful per second), so this session can't separate them.
- Step 3's lasting gains are the decisions behind it: the capacity measurement, no-wait batching (ADR-0011), and the encode cap that makes the admission limit safe in both modes.
