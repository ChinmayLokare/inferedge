# M2 gate: M1's final build against M2's

**Method:** three image sets alternated on Docker Compose in one session, 3
runs each, 2026-12-31 01:45 to 02:24 (`bench/ab_compose.sh`, harness
`22a6d1a`), k3d stopped, Jaeger and Prometheus running as in
earlier sessions. Free host memory at run start: 433 to 1,004 MB (each run's
`machine.txt`).

- **M1 final:** commit `775a4f0`, rebuilt from that commit (tag `m1final`),
  run with M1's shipped settings: `ADMISSION_LATENCY_TARGET_MS=200`,
  `INTERACTIVE_CAPACITY_RPS=19.9`, `MAX_WAIT_MS=10`; ONNX Runtime's default
  threads (the setting didn't exist yet).
- **Step 8:** the `m2s7` images. No serving code changed between step 7
  (`4eff54c`) and step 8 (`afb761d`), so they serve step 8's code.
- **M2 final:** commit `c87023e` (step 9). Steps 10 and 11 changed no
  serving code, so this is M2's serving build.

Same worker limits for all (1.5 CPUs, 2 GiB; gateway 0.5 CPU). The benchmark
sends `/v1/inference` with the 500 ms default deadline. Each cell: median
[min to max] across 3 runs; "achieved RPS" counts successful responses.

## M1 final (`775a4f0`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 17 [15 to 54] | 100 [94 to 100] | 100 [94 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 143 [137 to 154] | 297 [297 to 298] | 280 [262 to 282] | 54.6% [53.5% to 55.7%] | 22.5 [22.1 to 23.2] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 104 [103 to 161] | 278 [277 to 304] | 195 [192 to 221] | 71.2% [71.0% to 76.6%] | 28.7 [23.1 to 29.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [28 to 31] | 126 [110 to 150] | 126 [110 to 150] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.02] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 110 [103 to 118] | 277 [262 to 284] | 244 [230 to 249] | 49.6% [46.6% to 50.5%] | 25.0 [24.6 to 26.4] | 2.31 [2.25 to 2.32] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 95 [92 to 119] | 265 [194 to 265] | 174 [164 to 189] | 69.2% [67.4% to 73.7%] | 30.6 [26.3 to 32.6] | 2.81 [2.76 to 2.85] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 4] | 55 [54 to 92] | 55 [55 to 92] | 1.2% [0.1% to 1.5%] | 49.3 [49.2 to 50.0] | n/a | 68.7% [68.6% to 69.2%] |

## Step 8 (`afb761d`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 22 [17 to 27] | 39 [28 to 54] | 39 [28 to 54] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 20] | 39 [37 to 188] | 39 [37 to 187] | 0.0% [0.0% to 1.9%] | 49.9 [49.0 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 107 [106 to 142] | 199 [199 to 275] | 192 [192 to 252] | 24.7% [24.1% to 40.1%] | 74.7 [59.7 to 75.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [27 to 34] | 51 [42 to 53] | 51 [42 to 53] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 34 [33 to 187] | 48 [47 to 320] | 48 [47 to 311] | 0.0% [0.0% to 20.8%] | 50.0 [39.3 to 50.0] | 1.57 [1.53 to 3.85] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 83 [74 to 153] | 119 [105 to 374] | 116 [104 to 329] | 15.6% [10.4% to 52.5%] | 84.2 [46.9 to 89.3] | 5.32 [5.31 to 5.51] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 41 [39 to 70] | 41 [39 to 70] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |

## M2 final (`c87023e`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 22 [21 to 29] | 39 [39 to 67] | 39 [39 to 67] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 17] | 27 [24 to 48] | 27 [24 to 48] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 139 [99 to 198] | 257 [184 to 286] | 230 [178 to 263] | 36.0% [19.8% to 50.1%] | 63.3 [49.6 to 80.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 32 [31 to 36] | 59 [51 to 67] | 59 [51 to 67] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 34 [33 to 34] | 49 [49 to 52] | 49 [49 to 52] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.54 [1.54 to 1.57] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 80 [78 to 86] | 118 [108 to 155] | 117 [107 to 151] | 15.0% [11.3% to 22.5%] | 84.8 [77.3 to 88.5] | 5.36 [5.34 to 5.38] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 43 [43 to 44] | 43 [43 to 44] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |

## Before and after: M1 → M2

| Load | Mode | Successful/s | p95 (successes) | Errors |
|---|---|---|---|---|
| 10 | no batching | 10.0 → 10.0 | **100 → 39 ms** | 0% → 0% |
| 10 | batching | 10.0 → 10.0 | **126 → 59 ms** | 0% → 0% |
| 50 | no batching | **22.5 → 50.0** | **297 → 27 ms** | **54.6% → 0%** |
| 50 | batching | **25.0 → 50.0** | **277 → 49 ms** | **49.6% → 0%** |
| 100 | no batching | **28.7 → 63.3** | 278 → 257 ms (overlap) | **71.2% → 36.0%** |
| 100 | batching | **30.6 → 84.8** | **265 → 118 ms** | **69.2% → 15.0%** |
| 50 | cache-heavy | 49.3 → 50.0 | 55 → 43 ms (overlap) | 1.2% → 0% |

Bold: the ranges don't overlap. What did it, from the step reports:

- **The thread fix (step 2, M2 Problem 1)** is most of it: ONNX Runtime ran
  8 threads in a 1.5-CPU container and was throttled. One worker went from
  about 20 to 99.9 RPS of capacity, which also raised the admission limit
  from 4 to 10.
- **No wait before a batch (step 3, ADR-0011)** and the encode cap for
  unbatched requests (M2 Problem 3).
- At 100 RPS the platform is at one worker's capacity: it still rejects 15%
  (batching) to 36% (no batching), but fast, and what it admits meets the
  latency target.

## Step 9 on its own (step 8 → M2 final)

Every row overlaps (for example unbatched 100 RPS: 74.7 [59.7 to 75.6] →
63.3 [49.6 to 80.0] successful/s; batched 100 RPS: 84.2 [46.9 to 89.3] → 84.8
[77.3 to 88.5]). With one worker, step 9's round_robin, 30 s connection age
and worker counting cost nothing measurable. Its benefits need several workers
(k3d, [m2-step9-keda.md](m2-step9-keda.md)).

## The design's gate

The design's M2 gate was "adaptive batching matches or beats the best fixed
setting at every load". **As written it was not met:** the best fixed wait
turned out to be 0 ms, the design's adaptive rule lost to it, and a
utilization-gated version only matched it within the ranges (step 3, M2
Problem 2). ADR-0011 made "no wait" the default and kept the adaptive policy
as an option for heavier models, so M2 ships the best measured setting. The
table above is the milestone result.
