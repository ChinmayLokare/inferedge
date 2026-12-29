# M1 step 7 (`m1-lanes`): before and after

**Change:** two lanes in the worker's batcher (interactive first, bulk every 4th batch when both wait, no mixed batches) and per-lane deadline and admission in the gateway. The benchmark only sends interactive traffic, so this measures the cost of the new batcher. Commit `21db81e`.

**Method:** the same alternating session as step 6 (`bench/reports/m1-step6-capacity-admission.md` section 2): steps 5, 6 and 7 in turn on Docker Compose, 3 runs each. Each cell: median [min to max].

## Step 6 (`3420425`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 13 [12 to 26] | 89 [36 to 103] | 89 [36 to 103] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 132 [104 to 132] | 252 [211 to 253] | 206 [201 to 208] | 48.5% [44.5% to 50.0%] | 25.7 [24.9 to 27.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 154 [108 to 156] | 291 [218 to 293] | 202 [192 to 207] | 74.9% [71.2% to 75.2%] | 24.8 [24.7 to 28.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [23 to 27] | 89 [43 to 102] | 89 [43 to 102] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 89 [88 to 99] | 175 [175 to 196] | 168 [164 to 172] | 38.1% [35.1% to 39.7%] | 30.8 [30.1 to 32.3] | 2.35 [2.34 to 2.40] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 100 [89 to 100] | 210 [185 to 215] | 167 [150 to 171] | 68.5% [62.1% to 68.9%] | 31.4 [30.9 to 37.7] | 2.90 [2.89 to 2.91] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 59 [53 to 141] | 59 [53 to 141] | 0.4% [0.3% to 0.7%] | 49.5 [49.4 to 49.8] | n/a | 68.5% [68.5% to 68.7%] |


## Step 7 (`21db81e`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 14 [13 to 17] | 44 [36 to 50] | 44 [36 to 50] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 112 [106 to 115] | 271 [260 to 272] | 239 [206 to 245] | 48.3% [46.5% to 49.2%] | 25.8 [25.3 to 26.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 104 [103 to 107] | 259 [196 to 288] | 194 [177 to 195] | 70.0% [67.6% to 72.3%] | 29.7 [27.6 to 32.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 38 [28 to 94] | 97 [96 to 120] | 97 [96 to 120] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.02] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 99 [99 to 102] | 236 [221 to 240] | 194 [193 to 199] | 43.9% [42.9% to 44.5%] | 28.0 [27.6 to 28.5] | 2.34 [2.32 to 2.38] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 102 [97 to 107] | 259 [243 to 261] | 181 [177 to 189] | 70.2% [68.9% to 72.1%] | 29.6 [27.9 to 30.9] | 2.78 [2.76 to 2.81] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 4] | 67 [49 to 146] | 66 [49 to 145] | 0.6% [0.5% to 1.3%] | 49.5 [49.3 to 49.7] | n/a | 68.7% [68.4% to 68.8%] |


## Result: one small change, not explained

| Load | Setup | Step 6 | Step 7 |
|---|---|---|---|
| 50 | batching, successful RPS | 30.8 [30.1 to 32.3] | 28.0 [27.6 to 28.5] |
| 50 | batching, p95 of successes | 175 [175 to 196] ms | 236 [221 to 240] ms |
| 100 | batching, successful RPS | 31.4 [30.9 to 37.7] | 29.6 [27.9 to 30.9] |
| 100 | no batching, successful RPS | 24.8 [24.7 to 28.7] | 29.7 [27.6 to 32.3] |
| 10 | no batching, p95 | 89 [36 to 103] ms | 44 [36 to 50] ms |

- **At 50 RPS with batching the ranges don't overlap:** about 9% fewer successful requests and a higher p95. That could be a real cost of the new batcher (an event and a timed wait per batch instead of a queue) or noise.
- **Evidence for noise:** the no-batching path doesn't use the batcher and was not changed by this step, yet it moved about 15 to 20% *up* between the same two arms (100 RPS: 24.8 → 29.7, ranges don't overlap either).
- Not settled; logged as M1 Problem 16 and re-measured at the M1 gate.
