# M1 step 6 (`m1-capacity-admission`): capacity and admission

## 1. Capacity: rate sweeps on step 5 (`6a03492`)

`bench/sweep.py` sends one new text per request to `POST /v1/embed` (deadline 30 s, so the deadline doesn't decide the answer) at 10 to 60 RPS, 20 s per rate, after a warm-up and a drain wait. **Capacity** is the succeeded/s at the highest rate where that rate and every lower one have at least 95% succeeding and a p95 of at most 200 ms (the admission latency target).

| Sweep | Capacity (RPS) | Peak succeeded/s | Free memory start → end |
|---|---|---|---|
| r1 | 19.9 (offered 20; 25 RPS p95 214 ms) | 53.1 | 446 → 141 MB |
| r2 | 15.0 (offered 15; 20 RPS p95 350 ms) | 44.9 | 594 → 21 MB |
| r3 | 24.9 (offered 25; 30 RPS p95 1,625 ms) | 49.3 | 139 → 321 MB |
| **median** | **19.9** | 49.3 | |

Full tables: `2026-12-28-6a03492-sweep-r1..r3/summary.txt`.

- **The host was short of memory during all three** (down to 21 MB free, heavy paging), and single rates jump between about 200 ms and several seconds from one sweep to the next. The capacity is therefore a conservative, noisy estimate; it is one config value (`INTERACTIVE_CAPACITY_RPS`) and is re-derived when the machine is quieter.
- **The worker can push about 45 to 53 RPS through** when latency doesn't matter, but not while keeping p95 under 200 ms.
- **Discarded: `2026-12-28-d004156-sweep-r1`**, the first sweep. It had no warm-up (10 RPS p95 346 ms) and an older rule that picked 45 RPS after 35 and 40 had failed.

**Admission limit** (Little's law): `ceil(19.9 RPS x 0.2 s) = 4` texts in flight to the worker.

## 2. Before and after (A/B)

See section 2 below (written after the runs).

## 2. Before and after, on Docker Compose

**Method:** steps 5 (`6a03492`), 6 (`3420425`) and 7 (`21db81e`) alternated on Docker Compose, 3 runs each, 2026-12-29 15:28 to 16:06, harness `e14b974` (`bench/ab_compose.sh`). Compose instead of Kubernetes because Kubernetes left the laptop paging (M1 Problem 15); same images, worker limited to 1.5 CPUs and 2 GiB as in the manifests. Free host memory at run start: 727 to 1,341 MB. Each cell: median [min to max]; "achieved RPS" counts successful responses.

### Step 5 (`6a03492`), deadlines only

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 14 [14 to 24] | 92 [52 to 102] | 92 [52 to 102] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 340 [156 to 349] | 502 [426 to 515] | 510 [509 to 510] | 96.6% [96.2% to 98.6%] | 1.7 [0.7 to 1.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 182 [112 to 259] | 433 [403 to 475] | 513 [512 to 515] | 96.8% [75.0% to 99.0%] | 3.2 [1.0 to 24.4] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 27 [25 to 38] | 99 [96 to 110] | 99 [96 to 110] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 417 [312 to 428] | 492 [485 to 501] | 509 [508 to 522] | 97.8% [93.3% to 97.9%] | 1.1 [1.0 to 3.3] | 12.88 [12.36 to 14.07] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 145 [116 to 502] | 146 [119 to 502] | 514 [507 to 514] | 99.9% [99.8% to 99.9%] | 0.1 [0.1 to 0.2] | 13.55 [12.91 to 14.62] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 64 [57 to 81] | 64 [57 to 81] | 0.0% [0.0% to 0.0%] | 50.0 [49.9 to 50.0] | n/a | 68.6% [68.3% to 68.6%] |


### Step 6 (`3420425`), admission

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 13 [12 to 26] | 89 [36 to 103] | 89 [36 to 103] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 132 [104 to 132] | 252 [211 to 253] | 206 [201 to 208] | 48.5% [44.5% to 50.0%] | 25.7 [24.9 to 27.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 154 [108 to 156] | 291 [218 to 293] | 202 [192 to 207] | 74.9% [71.2% to 75.2%] | 24.8 [24.7 to 28.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 24 [23 to 27] | 89 [43 to 102] | 89 [43 to 102] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.01 [1.01 to 1.01] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 89 [88 to 99] | 175 [175 to 196] | 168 [164 to 172] | 38.1% [35.1% to 39.7%] | 30.8 [30.1 to 32.3] | 2.35 [2.34 to 2.40] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 100 [89 to 100] | 210 [185 to 215] | 167 [150 to 171] | 68.5% [62.1% to 68.9%] | 31.4 [30.9 to 37.7] | 2.90 [2.89 to 2.91] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 59 [53 to 141] | 59 [53 to 141] | 0.4% [0.3% to 0.7%] | 49.5 [49.4 to 49.8] | n/a | 68.5% [68.5% to 68.7%] |


### Result: admission ends the collapse

| Load | Setup | Successful RPS, step 5 → 6 | p95 of successes | p95 incl. failures |
|---|---|---|---|---|
| 50 | batching | 1.1 [1.0 to 3.3] → **30.8 [30.1 to 32.3]** | 492 → 175 ms | 509 → 168 ms |
| 100 | batching | 0.1 [0.1 to 0.2] → **31.4 [30.9 to 37.7]** | 146 → 210 ms | 514 → 167 ms |
| 50 | no batching | 1.7 [0.7 to 1.9] → **25.7 [24.9 to 27.6]** | 502 → 252 ms | 510 → 206 ms |
| 100 | no batching | 3.2 [1.0 to 24.4] → **24.8 [24.7 to 28.7]** | 433 → 291 ms | 513 → 202 ms |
| 10 | both | 10.0 → 10.0, 0% failed | ranges overlap | |

- **Goodput is back** above the v1 levels measured on Kubernetes, and admitted requests have a p95 near the 200 ms target the limit was sized for.
- **Excess load is turned away fast:** the p95 of *all* requests, failures included, fell from about 510 ms to about 170 ms, because rejections are immediate instead of waiting out the deadline.
- **Batches got smaller** (13 to 14 → about 2.4 items): with 4 texts in flight there is little to batch. Throughput still rose because the worker no longer computes answers nobody waits for.
- **Cache workload:** 0.4% [0.3% to 0.7%] of requests now fail (0% before). Its misses (about 31% of 50 RPS) go through the same limit of 4 and a few are rejected.
- The error rate at 50 RPS is 38%: offered load is above the measured capacity, so about a third is rejected by design.
