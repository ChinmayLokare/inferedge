# M1 step 9 (`m1-tracing`): before and after

**Change:** OpenTelemetry tracing in gateway and worker, exported to Jaeger, at a sample ratio of 1.0 (every request traced). Commit `a50494d`.

**Method:** step 8 (`d45187f`, no tracing) and step 9 alternating on Docker Compose with Jaeger running, 3 runs each, 2026-12-29 16:33 to 16:58, harness `e14b974`. Free host memory at run start: 543 to 853 MB. Each cell: median [min to max].

## Step 8 (`d45187f`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 15 [14 to 15] | 96 [94 to 96] | 96 [94 to 96] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 106 [100 to 140] | 250 [210 to 285] | 205 [194 to 230] | 46.4% [40.7% to 51.7%] | 26.7 [24.1 to 29.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 117 [100 to 148] | 252 [230 to 291] | 197 [187 to 200] | 73.3% [68.9% to 74.6%] | 26.6 [25.2 to 31.1] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 26 [23 to 31] | 113 [97 to 151] | 113 [97 to 151] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 119 [94 to 125] | 279 [241 to 300] | 254 [200 to 277] | 50.8% [42.8% to 53.1%] | 24.6 [23.2 to 28.6] | 2.31 [2.29 to 2.42] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 94 [91 to 98] | 247 [204 to 269] | 170 [160 to 179] | 68.2% [65.6% to 69.9%] | 31.8 [29.7 to 34.2] | 2.80 [2.71 to 2.81] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 69 [55 to 80] | 69 [55 to 80] | 0.4% [0.2% to 0.5%] | 49.7 [49.7 to 49.9] | n/a | 68.6% [68.5% to 68.6%] |


## Step 9 (`a50494d`), sample ratio 1.0

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 17 [16 to 18] | 105 [103 to 106] | 105 [103 to 106] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 157 [124 to 167] | 300 [296 to 312] | 282 [271 to 282] | 57.0% [52.5% to 59.2%] | 21.4 [20.3 to 23.5] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 110 [104 to 112] | 298 [280 to 307] | 202 [190 to 202] | 74.1% [71.1% to 74.6%] | 25.9 [25.3 to 28.8] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 26 [24 to 51] | 119 [81 to 152] | 119 [81 to 152] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.02 [1.01 to 1.02] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 140 [126 to 141] | 273 [270 to 301] | 242 [235 to 264] | 53.2% [51.3% to 55.8%] | 23.3 [21.9 to 24.3] | 2.31 [2.26 to 2.36] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 108 [101 to 141] | 269 [265 to 312] | 188 [178 to 201] | 72.5% [70.7% to 75.4%] | 27.3 [24.4 to 29.1] | 2.78 [2.71 to 2.84] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 4] | 92 [86 to 93] | 88 [86 to 93] | 0.7% [0.1% to 1.4%] | 49.7 [49.0 to 49.9] | n/a | 68.6% [68.5% to 68.7%] |


## Result: tracing every request costs 10 to 20% under overload

| Load | Setup | Step 8 | Step 9 |
|---|---|---|---|
| 50 | no batching, successful RPS | 26.7 [24.1 to 29.6] | 21.4 [20.3 to 23.5] |
| 100 | batching, successful RPS | 31.8 [29.7 to 34.2] | 27.3 [24.4 to 29.1] |
| 10 | no batching, p95 | 96 [94 to 96] ms | 105 [103 to 106] ms |
| 50 | cache workload, p95 | 69 [55 to 80] ms | 92 [86 to 93] ms |

- **These ranges don't overlap.** Creating, recording and exporting spans for every request uses CPU in a gateway limited to 0.5 CPU and a worker limited to 1.5 CPUs.
- **Response:** the default `TRACE_SAMPLE_RATIO` drops to 0.1. Every request still carries trace context, but only one in ten is recorded and exported. The M1 gate compares the final build (0.1) against step 8 (no tracing) to measure what remains. See M1 Problem 18.
