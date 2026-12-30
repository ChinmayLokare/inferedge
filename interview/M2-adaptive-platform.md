# M2: Adaptive platform

> 🚧 Draft. The problem log is filled in as M2 goes; the rest is written when M2 is done.

## Level N: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: Eight threads in a 1.5-CPU box 🧵
- **Symptom:** measuring inference time per batch size (step 2) gave erratic numbers: one text took 5.3 ms at the median but 70.2 ms at p90, and batches of 4 were faster than batches of 3 ([bench/reports/2026-12-29-775a4f0-batchtable-r1](../bench/reports/2026-12-29-775a4f0-batchtable-r1/summary.txt)).
- **Cause:** the worker container is limited to 1.5 CPUs (150 ms of CPU per 100 ms period), but it sees all 8 of the host's logical CPUs, and ONNX Runtime starts one thread per core by default. Its threads used the quota up early in each period, and the kernel then paused the container until the next period. In 40 calls with batches of 16 the container was throttled in 47 periods.
- **Fix:** `ORT_INTRA_OP_THREADS` (default 1) sets ONNX Runtime's thread count ([worker/model.py](../worker/model.py)).
- **Result:** in the same container, one text went from 15.7 ms median and 79.3 ms p90 to 5.4 and 6.1 ms, and a batch of 16 from 101.2 / 188.1 ms to 54.7 / 80.5 ms, with zero throttled periods. The new batch table grows smoothly from 9.4 ms for 1 text to 55.9 ms for 16.
- **Lesson:** a container's CPU limit is invisible to libraries that size thread pools from the core count. This sat under every M0 and M1 benchmark, and probably explains the light-load tail of about 90 ms seen throughout M1.
- **End to end** (final M1 build against the fix, alternating on compose, 3 runs each; [bench/reports/m2-step2-batch-table.md](../bench/reports/m2-step2-batch-table.md)): at 50 RPS with batching, successful requests per second went from 25.1 to 49.8 and p95 from 271 to 53 ms, with failures from 49% to 0.3%; at 100 RPS without batching from 25.6 to 90.4 per second. The light-load p95 fell from about 95 to 40 to 50 ms.
- **New puzzle:** without batching the worker now beats batching at 100 RPS (90.4 against 62.3); the admission limit of 4, measured while throttled, keeps batches small. Step 3 has to deal with it.
