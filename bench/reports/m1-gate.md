# M1 gate: v1 against the final M1 build

**Question:** after M1, does the platform protect itself under overload, and what did it cost?

**Method:** three builds alternated on Docker Compose in one session, 3 runs each, 2026-12-29 17:09 to 17:48 (`bench/ab_compose.sh`, harness `e14b974`):

- **v1:** commit `53214e6`, the M0 baseline commit, rebuilt from that commit.
- **Step 8:** commit `d45187f`, everything before tracing (runs r4 to r6).
- **Final:** commit `775a4f0`, all of M1 (tracing at sample ratio 0.1).

Compose instead of Kubernetes because Kubernetes left the 7.9 GB laptop paging (M1 Problem 15). Same images, worker limited to 1.5 CPUs and 2 GiB, gateway to 0.5 CPU, as in the manifests. Absolute numbers therefore differ from `baseline-v1.md` (Kubernetes, with ingress); all three builds here ran under the same conditions. Free host memory at run start: 438 to 755 MB. Each cell: median [min to max]; "achieved RPS" counts successful responses; the benchmark sends `/v1/inference`, so M1 builds apply the 500 ms interactive deadline.

## v1 (`53214e6`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 12 [11 to 32] | 28 [13 to 60] | 28 [13 to 60] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 1314 [1308 to 1598] | 9015 [8066 to 9438] | 10013 [10012 to 10015] | 50.8% [46.4% to 67.3%] | 16.4 [10.9 to 17.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 1061 [986 to 1147] | 8322 [7921 to 8813] | 10012 [10007 to 10015] | 80.6% [76.5% to 85.9%] | 13.0 [9.6 to 16.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 23 [23 to 27] | 98 [59 to 100] | 98 [59 to 100] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 4728 [2554 to 5897] | 8834 [4737 to 9239] | 9918 [4737 to 10004] | 4.6% [0.0% to 8.5%] | 31.8 [30.5 to 40.5] | 14.25 [13.51 to 14.27] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 5349 [4527 to 5758] | 9410 [9227 to 9812] | 10011 [10006 to 10013] | 73.1% [67.3% to 73.9%] | 18.2 [17.4 to 21.8] | 14.58 [14.54 to 14.83] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 102 [77 to 113] | 102 [77 to 113] | 0.0% [0.0% to 0.0%] | 49.9 [49.8 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Step 8 (`d45187f`), runs r4 to r6

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 14 [14 to 15] | 89 [46 to 99] | 89 [46 to 99] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 105 [100 to 111] | 277 [242 to 294] | 229 [200 to 264] | 46.2% [44.4% to 47.8%] | 26.8 [26.1 to 27.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 105 [102 to 109] | 275 [210 to 280] | 195 [190 to 198] | 71.3% [70.2% to 71.5%] | 28.7 [28.4 to 29.5] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 25 [24 to 56] | 100 [52 to 157] | 100 [52 to 157] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 97 [94 to 108] | 257 [250 to 269] | 218 [211 to 240] | 45.5% [43.0% to 48.7%] | 27.2 [25.6 to 28.4] | 2.36 [2.34 to 2.40] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 95 [93 to 99] | 243 [242 to 264] | 174 [174 to 217] | 68.7% [68.0% to 70.4%] | 31.3 [27.5 to 31.7] | 2.82 [2.80 to 2.84] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 57 [56 to 84] | 57 [56 to 84] | 0.5% [0.0% to 0.6%] | 49.7 [49.5 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Final (`775a4f0`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 14 [14 to 18] | 92 [91 to 101] | 92 [91 to 101] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 119 [102 to 139] | 291 [285 to 292] | 259 [251 to 265] | 51.4% [46.6% to 52.7%] | 24.3 [23.5 to 26.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 105 [101 to 147] | 258 [204 to 292] | 185 [180 to 201] | 69.6% [69.0% to 74.5%] | 30.3 [25.3 to 30.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [23 to 53] | 85 [58 to 167] | 85 [58 to 167] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 92 [87 to 120] | 228 [226 to 275] | 197 [193 to 249] | 41.2% [39.8% to 50.4%] | 29.3 [24.6 to 30.0] | 2.33 [2.30 to 2.39] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 98 [96 to 160] | 255 [217 to 273] | 181 [168 to 199] | 69.8% [68.7% to 76.1%] | 30.0 [23.8 to 31.3] | 2.76 [2.73 to 2.82] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 4] | 83 [51 to 94] | 82 [51 to 98] | 0.6% [0.6% to 0.7%] | 49.5 [49.5 to 49.7] | n/a | 68.7% [68.7% to 69.0%] |


## Before and after: v1 → final

| Load | Setup | Successful RPS | p95 of successes | p95 incl. failures | Failed |
|---|---|---|---|---|---|
| 100 | batching | 18.2 [17.4 to 21.8] → **30.0 [23.8 to 31.3]** | 9,410 → **255 ms** | 10,011 → **181 ms** | 73.1% → 69.8% |
| 100 | no batching | 13.0 [9.6 to 16.0] → **30.3 [25.3 to 30.9]** | 8,322 → **258 ms** | 10,012 → **185 ms** | 80.6% → 69.6% |
| 50 | no batching | 16.4 [10.9 to 17.9] → **24.3 [23.5 to 26.3]** | 9,015 → **291 ms** | 10,013 → **259 ms** | 50.8% → 51.4% |
| 50 | batching | 31.8 [30.5 to 40.5] → 29.3 [24.6 to 30.0] | 8,834 → **228 ms** | 9,918 → **197 ms** | 4.6% → 41.2% |
| 10 | batching (default) | 10.0 → 10.0 | 98 [59 to 100] → 85 [58 to 167] ms | same | 0% → 0% |
| 10 | no batching | 10.0 → 10.0 | 28 [13 to 60] → **92 [91 to 101] ms** | same | 0% → 0% |
| 50 | cache workload | 49.9 → 49.5 | 102 [77 to 113] → 83 [51 to 94] ms | same | 0% → 0.6% |

**What M1 achieved:**

- **Overload no longer means 10-second waits.** In every overloaded setting the p95 of successful requests fell from 8 to 9 seconds to 230 to 290 ms, and the p95 including failures from about 10 s to about 0.2 s: rejected requests are turned away in milliseconds.
- **Useful throughput at 100 RPS is 65% to 133% higher**, because the worker no longer computes answers nobody waits for.

**What it cost, and what is still open:**

- **50 RPS with batching:** v1 got about 8% more requests through (31.8 against 29.3; the ranges just miss each other), but at a p95 of 8.8 s. M1 rejects 41% to keep admitted requests near 230 ms. The admission limit of 4 comes from capacity sweeps on a laptop short of memory (Problem 13), so it is probably conservative; re-measuring capacity is the next lever.
- **10 RPS without batching:** p95 rose from 28 to 92 ms (ranges don't overlap) while p50 stayed at 12 to 14 ms. **Update (M2 step 1):** a bisect over all 8 builds gave v1's own image 89 ms in another session; this was noise, not a regression ([m2-step1-recheck.md](m2-step1-recheck.md)).
- **Tracing at 0.1** costs nothing measurable here: step 8 and final overlap in every overloaded row.
- **Cache workload:** 0.6% of requests now fail: misses go through the same admission limit.

## The running-example incident: `MAX_WAIT_MS` 10 → 500

`bench/slo_incident_check.py` on the final build: 10 RPS of new texts to `/v1/embed`, polling Prometheus for `InteractiveLatencyBurnRateFast`.

| Run | Worker | Responses | p50 / p95 of successes | Alert |
|---|---|---|---|---|
| `2026-12-29-775a4f0-incident-r1` | `MAX_WAIT_MS=500` | 2,311 × 200, 1,802 × 503, 1 × 502 | 321 / 440 ms | pending at 291 s, **firing at 411 s** |
| `2026-12-29-775a4f0-incident-r3` (control) | `MAX_WAIT_MS=10` | 4,213 × 200 | 23 / 45 ms | never pending in 420 s |

- **v1 could not notice this incident at all.** M1 raises a page about 7 minutes after it starts.
- **Why 291 s to pending:** the 1-hour window still held the gate benchmark's healthy traffic, which diluted the error ratio at first. The 2-minute `for:` then delays firing.
- **Run r2 is invalid** (see its `NOTE.txt`): Prometheus was recreated without `-V`, kept the incident's data, and the alert was still firing.

## Parity

`make parity` now runs the worker's own `EmbeddingModel.encode` (M1 Problem 7): max absolute difference from PyTorch 0.00000016, cosine 1.00000004 for the running example. Passed.
