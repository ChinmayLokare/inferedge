# M1 step 5 (`m1-deadlines`): before and after

**Change:** every request has a deadline (default 500 ms; the benchmark sends none, so all its requests get 500 ms). The gateway gives up at the deadline with `503 deadline_exceeded`; the worker drops requests that expire before inference starts. Commit `6a03492`.

**Method:** alternating runs, step 4 (`71fc7e3`) then step 5 (`6a03492`), 3 each, 2026-12-28 14:50 to 15:32, harness `41bd8c7`. Free host memory at run start: 483 to 1,044 MB, with heavy paging in several runs (see each `machine.txt`). Each cell: median [min to max]. "achieved RPS" counts successful responses only.

## Step 4 (`71fc7e3`), runs r4 to r6

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 53 [15 to 98] | 191 [82 to 1828] | 191 [82 to 1828] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1951 [1700 to 2537] | 2821 [2810 to 4862] | 10019 [10014 to 10103] | 44.3% [41.2% to 51.5%] | 20.8 [19.7 to 24.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 5001 [2180 to 8468] | 8673 [3349 to 10313] | 14012 [10077 to 15095] | 74.8% [73.9% to 76.4%] | 17.4 [17.4 to 18.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 41 [28 to 121] | 187 [112 to 526] | 187 [112 to 526] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.08 [1.04 to 1.25] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 5158 [3250 to 6582] | 9786 [8913 to 13632] | 10006 [8917 to 14524] | 9.2% [0.1% to 40.2%] | 30.3 [18.9 to 33.5] | 14.64 [14.46 to 14.71] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5869 [5461 to 6242] | 9636 [9615 to 9831] | 10019 [10004 to 12048] | 77.8% [71.0% to 89.8%] | 14.3 [6.8 to 19.3] | 14.56 [14.51 to 14.82] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 5 [3 to 14] | 70 [59 to 400] | 70 [59 to 400] | 0.0% [0.0% to 0.0%] | 49.9 [49.9 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Step 5 (`6a03492`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 16 [16 to 20] | 86 [43 to 170] | 86 [43 to 170] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 343 [310 to 400] | 507 [426 to 798] | 524 [516 to 524] | 98.3% [92.5% to 99.2%] | 0.8 [0.4 to 3.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 214 [207 to 217] | 432 [305 to 772] | 587 [528 to 1499] | 94.5% [93.9% to 99.2%] | 5.3 [0.8 to 6.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [25 to 67] | 102 [66 to 146] | 102 [66 to 146] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 354 [191 to 484] | 500 [465 to 538] | 511 [509 to 527] | 96.1% [94.2% to 96.7%] | 1.9 [1.6 to 2.8] | 13.04 [11.89 to 13.81] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 178 [115 to 386] | 447 [291 to 447] | 514 [514 to 1423] | 99.0% [99.0% to 99.9%] | 1.0 [0.1 to 1.0] | 12.33 [9.60 to 13.73] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 5 [4 to 312] | 112 [78 to 3019] | 112 [78 to 3098] | 0.0% [0.0% to 33.3%] | 50.0 [31.0 to 50.0] | n/a | 68.6% [68.6% to 93.4%] |


## Result: latency is bounded, but goodput collapsed under overload

| Load | Setup | Successful RPS, step 4 → step 5 | Failed | p95 incl. failures |
|---|---|---|---|---|
| 50 | batching | 30.3 [18.9 to 33.5] → **1.9 [1.6 to 2.8]** | 9% → 96% | 10,006 → 511 ms |
| 50 | no batching | 20.8 [19.7 to 24.7] → **0.8 [0.4 to 3.7]** | 44% → 98% | 10,019 → 524 ms |
| 100 | batching | 14.3 [6.8 to 19.3] → **1.0 [0.1 to 1.0]** | 78% → 99% | 10,019 → 514 ms |
| 100 | no batching | 17.4 [17.4 to 18.4] → **5.3 [0.8 to 6.0]** | 75% → 95% | 14,012 → 587 ms |
| 10 | both | 10.0 → 10.0 | 0% → 0% | ranges overlap |

- **What worked:** every request now ends within about 0.5 s instead of 10 s or more.
- **What broke:** almost no request succeeds once load exceeds capacity. The worker only drops a request whose deadline has *already* passed when inference would start. Under overload, queue wait plus a batch's inference time is longer than 500 ms, so nearly every request the worker computes finishes after the gateway has given up. Without batching, every request runs at once in its own thread, so all of them slow down together and all miss the deadline.
- **What fixes it:** admission (step 6), which limits how much work is in flight so that admitted requests finish in time, and a worker check that skips a request that can no longer finish before its deadline.
- **Cache workload:** one step-5 run had 33% failures and a 3 s p95, the first failures in this workload. It runs right after the 100 RPS phase; re-checked after step 6.

Step 5 is kept as a step: deadlines are required by admission, and this result is the "before" that step 6 must beat. See M1 Problem 12.
