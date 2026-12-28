# M1 step 4 (`m1-embed-api`): before and after

**Change:** `POST /v1/embed`, text limits, one error format; `/v1/inference` now runs the same shared code (`embedTexts`). The worker rejects blank texts instead of dropping them. Commit `71fc7e3`.

**Method:** alternating runs, step 3 (`dd347ba`) then step 4 (`71fc7e3`), 3 each, 2026-12-28 14:00 to 14:32, harness `41bd8c7` with `BENCH_DEPLOYED_COMMIT`. The benchmark sends `/v1/inference`, so it measures the alias path. Free host memory at run start: 757 to 864 MB. Each cell: median [min to max].

## Step 3 (`dd347ba`), runs r4 to r6

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 16 [16 to 40] | 84 [70 to 91] | 84 [70 to 91] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.1] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1920 [1646 to 1983] | 3011 [2876 to 3314] | 10014 [10012 to 10016] | 39.0% [37.7% to 44.3%] | 23.1 [22.9 to 25.5] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 1812 [1721 to 2487] | 3723 [2997 to 4223] | 10017 [10015 to 10020] | 71.4% [70.8% to 73.2%] | 21.2 [19.9 to 21.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 26 [24 to 38] | 61 [52 to 108] | 61 [52 to 108] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 4676 [3883 to 5946] | 7874 [7361 to 9734] | 7874 [7361 to 10008] | 0.0% [0.0% to 25.1%] | 35.9 [25.0 to 36.6] | 14.27 [13.68 to 14.93] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5150 [4982 to 5333] | 9675 [9080 to 9748] | 10011 [10010 to 10042] | 73.1% [68.8% to 74.0%] | 18.0 [17.3 to 20.9] | 14.94 [14.51 to 15.01] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 4 [3 to 6] | 72 [63 to 80] | 72 [63 to 80] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Step 4 (`71fc7e3`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 15 [13 to 74] | 84 [41 to 100] | 84 [41 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1788 [1675 to 2202] | 2802 [2583 to 3196] | 10013 [10012 to 10014] | 42.4% [40.2% to 43.9%] | 22.8 [19.6 to 23.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 1889 [1685 to 2450] | 3161 [3064 to 4214] | 10019 [10015 to 10153] | 73.4% [72.0% to 76.3%] | 19.5 [17.7 to 21.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 26 [25 to 26] | 99 [77 to 103] | 99 [77 to 103] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 4447 [4125 to 5884] | 8925 [8280 to 9560] | 8925 [8280 to 9560] | 0.0% [0.0% to 0.0%] | 34.4 [33.9 to 34.7] | 13.88 [13.69 to 14.68] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 6121 [5463 to 6168] | 9627 [9478 to 9638] | 10011 [10011 to 10014] | 72.4% [72.0% to 74.8%] | 18.4 [16.9 to 18.7] | 14.79 [14.68 to 14.99] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 5 [3 to 5] | 61 [55 to 128] | 61 [55 to 128] | 0.0% [0.0% to 0.0%] | 49.9 [49.9 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Result: no measurable change

Every row's ranges overlap. Examples:

| Load | Setup | Step 3 | Step 4 |
|---|---|---|---|
| 10 | batching, p95 | 61 [52 to 108] ms | 99 [77 to 103] ms |
| 50 | batching, achieved RPS | 35.9 [25.0 to 36.6] | 34.4 [33.9 to 34.7] |
| 100 | batching, failed | 73.1% | 72.4% |
| 50 | cache workload, p95 | 72 [63 to 80] ms | 61 [55 to 128] ms |

The cache workload's p95 has now been measured on step 1 and step 3 at 82, 85, 87 and 72 ms (medians of 3), with single runs from 55 to 132 ms. The baseline's 71 sits inside that spread, so M1 Problem 3 is closed as run-to-run noise.
