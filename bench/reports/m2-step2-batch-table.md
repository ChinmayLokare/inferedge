# M2 step 2 (`m2-batch-table`): ONNX Runtime threads, and the batch table

**Change:** ONNX Runtime's intra-op thread count comes from `ORT_INTRA_OP_THREADS` (default 1) instead of its default of one thread per visible core (8) in a worker limited to 1.5 CPUs (M2 Problem 1). Commit `c0cc45f`.

## Inference time per batch size, in the compose worker

| Threads | Batch 1 median / p90 | Batch 16 median / p90 | Throttled periods (40 calls of 16) |
|---|---|---|---|
| default (8) | 15.7 / 79.3 ms | 101.2 / 188.1 ms | 47 |
| 1 | 5.4 / 6.1 ms | 54.7 / 80.5 ms | 0 |
| 2 | 4.9 / 6.6 ms | 49.5 / 67.5 ms | 20 |

(From a probe that rebuilt the session with each thread count in the running container and read `/sys/fs/cgroup/cpu.stat`.)

`bench/batch_table.py` after the fix (`2026-12-29-c0cc45f-batchtable-r1`): 9.4 ms for 1 text rising smoothly to 55.9 ms for 16, about 3.5 ms per text at 16. Written to `models/batch_table.yaml` for step 3. The run before the fix (`2026-12-29-775a4f0-batchtable-r1`) is kept with a note.

## Before and after, on Docker Compose

Final M1 build (`775a4f0`, runs r7 to r9) and step 2 alternating, 3 runs each, 2026-12-29 19:50 to 20:16. Free host memory at run start: 500 to 671 MB. Each cell: median [min to max].

### Final M1 (`775a4f0`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 15 [14 to 15] | 95 [72 to 99] | 95 [72 to 99] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 142 [122 to 144] | 288 [239 to 290] | 258 [205 to 259] | 52.4% [50.6% to 53.7%] | 23.6 [23.0 to 24.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 113 [112 to 163] | 294 [290 to 302] | 203 [202 to 215] | 74.2% [73.4% to 77.0%] | 25.6 [22.8 to 26.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 27 [26 to 29] | 93 [52 to 105] | 93 [52 to 105] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 107 [101 to 108] | 271 [251 to 297] | 244 [215 to 255] | 49.3% [45.6% to 49.6%] | 25.1 [25.1 to 27.0] | 2.33 [2.29 to 2.33] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 99 [97 to 99] | 266 [210 to 275] | 175 [170 to 182] | 70.7% [68.3% to 70.8%] | 29.2 [29.1 to 31.6] | 2.74 [2.73 to 2.78] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 4] | 81 [54 to 122] | 80 [54 to 122] | 1.0% [0.2% to 1.4%] | 49.5 [49.3 to 49.9] | n/a | 68.7% [68.7% to 68.7%] |


### Step 2 (`c0cc45f`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 20 [20 to 21] | 40 [38 to 40] | 40 [38 to 40] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 16] | 27 [21 to 41] | 27 [21 to 40] | 0.3% [0.0% to 1.0%] | 49.8 [49.5 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 17 [16 to 37] | 61 [54 to 101] | 59 [49 to 95] | 9.6% [8.5% to 35.6%] | 90.4 [64.1 to 91.5] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 29 [28 to 37] | 50 [41 to 51] | 50 [41 to 51] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 34 [34 to 41] | 53 [51 to 113] | 53 [51 to 109] | 0.3% [0.3% to 10.5%] | 49.8 [44.7 to 49.8] | 1.59 [1.57 to 1.79] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 44 [43 to 44] | 73 [67 to 111] | 64 [61 to 91] | 37.6% [36.4% to 43.4%] | 62.3 [56.5 to 63.4] | 2.50 [2.44 to 2.51] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 38 [35 to 39] | 38 [35 to 39] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Result: the largest gain in the project so far

| Load | Setup | Successful RPS | p95 of successes | Failed |
|---|---|---|---|---|
| 50 | batching | 25.1 [25.1 to 27.0] → **49.8 [44.7 to 49.8]** | 271 → **53 ms** | 49.3% → 0.3% |
| 100 | batching | 29.2 [29.1 to 31.6] → **62.3 [56.5 to 63.4]** | 266 → **73 ms** | 70.7% → 37.6% |
| 100 | no batching | 25.6 [22.8 to 26.4] → **90.4 [64.1 to 91.5]** | 294 → **61 ms** | 74.2% → 9.6% |
| 10 | no batching | 10.0 → 10.0 | 95 [72 to 99] → **40 [38 to 40] ms** | 0% → 0% |
| 10 | batching | 10.0 → 10.0 | 93 [52 to 105] → **50 [41 to 51] ms** | 0% → 0% |
| 50 | cache workload | 49.5 → 50.0 | 81 → **38 ms** | 1.0% → 0% |

- Every row improves, and in every overloaded row the ranges don't overlap.
- **No batching now beats batching at 100 RPS** (90.4 against 62.3). With one thread per inference, several requests running side by side use the 1.5 CPUs better than one batch at a time, and the admission limit of 4 texts (from capacity measured while throttled) keeps batches small. Step 3's adaptive batcher and the re-derived limit must account for this.
- The light-load tail of about 90 ms seen throughout M1 is gone (40 to 50 ms).
