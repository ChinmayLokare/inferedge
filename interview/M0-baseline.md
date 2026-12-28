# M0: Baseline and skeleton

> 🚧 Draft. Only the problem log is filled in so far; the rest is written when M0 is done.

## Level N: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: The model export crashed on a fresh clone 📦 (open)
- **Symptom:** `python model/export_onnx.py` failed with `ModuleNotFoundError: No module named 'onnxscript'`.
- **Cause:** the model scripts have no requirements file. Newer PyTorch (2.16 here) exports ONNX through `onnxscript`, which isn't installed with PyTorch.
- **Fix:** not yet. Planned: a pinned requirements file for `model/`.
- **Result:** with `onnxscript` and `onnx` added by hand, the export worked and `verify_parity.py` reported a max absolute difference of 0.00000016 (run 2026-12-27, torch 2.16.0+cpu, onnxruntime 1.32.0).

### Problem 2: The parity check can't fail (open)
- **Symptom:** `verify_parity.py` prints differences but always exits 0.
- **Cause:** no threshold in the script.
- **Fix:** not yet.

### Problem 3: Docker Compose starts with blank settings without a `.env` file ⚙️ (open)
- **Symptom:** `docker compose config` warns that every variable is blank.
- **Cause:** `docker-compose.yml` uses `${VAR}` with no defaults, and `.env` is git-ignored (correctly).
- **Effect:** the worker would crash on `int("")`, and the gateway would look for the worker at its own `localhost`.
- **Fix:** not yet. Planned: defaults in the compose file (`${VAR:-value}`).

### Problem 4: The worker needs the internet to start 🌐 (open)
- **Symptom:** worker logs show `Loading tokenizer` with a Hugging Face Hub warning at every start.
- **Cause:** `worker/model.py` calls `AutoTokenizer.from_pretrained` at startup, so the tokenizer is downloaded each time. This is already listed in design doc section 5.

### Problem 5: The v1 p95 numbers hid failures 📉 (open)
- **Symptom:** v1 reported p95 ≈ 9 s at 50 and 100 RPS.
- **Cause:** `bench/benchmark.py` computes percentiles over successful requests only. In the v1 CSV, 358 of 1000 (no batching, 50 RPS), 1607 of 2000 (no batching, 100 RPS) and 1390 of 2000 (batching, 100 RPS) requests failed and were left out. The gateway gives up on the worker after 10 s, which caps the p95.
- **Fix:** the benchmark now reports `error_rate`, `failures_by_kind` (for example `502:572`) and `p95_all_ms`, a p95 over every request ([bench/benchmark.py](../bench/benchmark.py)).
- **Result:** the first M0 run showed 57% errors at 50 RPS with no batching, and 77–81% at 100 RPS in both modes. At 100 RPS there were also 503 admission rejections that v1 never reported (`bench/reports/2026-12-27-bbef0d5-r1`).

### Problem 6: Two identical runs disagreed by 2.6x 🎲
- **Symptom:** same commit, same machine, minutes apart. At 50 RPS with batching, p95 was 3106 ms in run 1 and 8046 ms in run 2, and throughput was 43.5 vs 35.7 RPS (`bench/reports/2026-12-27-bbef0d5-r1` and `-r2`).
- **Cause:** 50 RPS sits just above what one worker can handle, so a small change in capacity decides how long the queue grows. One run can't support a before-and-after claim.
- **Fix:** the baseline is now 3 repeat runs, combined into a median with a min-to-max range by [bench/aggregate.py](../bench/aggregate.py).

### Problem 7: The cache test inherited the overload before it 🧹
- **Symptom:** in both runs the cache workload had p95 of 6–7 s, and its hit rate was 50% in run 1 (v1 reported 69%).
- **Cause (likely):** the cache test runs straight after the 100 RPS overload. The worker keeps processing requests whose clients already gave up, so the cache test queued behind that backlog.
- **Fix:** `wait_until_drained()` sends probe requests until 3 in a row answer in under 200 ms, before every run ([bench/benchmark.py](../bench/benchmark.py)).
- **Result:** in all 3 baseline runs after the fix, the cache workload had a 68.6% hit rate and p50 of 4 ms, and draining took up to 7.2 s ([bench/reports/baseline-v1.md](../bench/reports/baseline-v1.md)). That confirms the backlog was the cause.

### Problem 8: A one-off stall at 10 RPS 🥶 (open)
- **Symptom:** in run 1, no batching at 10 RPS gave p50 of 21 ms but p95 of 2686 ms. Run 2 gave 74 ms.
- **Cause:** unknown. It was the first run after a worker restart; possible causes are a cold start or CPU throttling.
- **Result:** it didn't come back. In the 4 later runs, p95 at 10 RPS with no batching stayed between 57 and 100 ms.

### Problem 9: Batching at 50 RPS sometimes collapses 💥 (open, M1 fixes)
- **Symptom:** across 5 runs, batching at 50 RPS delivered 43.5, 35.7, 8.1, 18.3 and 30.2 RPS, with error rates from 0% to 75.5% ([bench/reports/baseline-v1.md](../bench/reports/baseline-v1.md)).
- **Cause (hypothesis):** one worker handles a little under 50 RPS, so the queue always grows. If waits reach the gateway's 10 s timeout, the worker keeps computing answers nobody is waiting for (v1 has no deadlines and no cancellation), and useful throughput collapses. Whether a run tips over depends on chance in its first seconds.
- **Fix:** M1 adds deadlines, dropping expired work, and admission sized by Little's law.
- **Lesson:** at 50 RPS, a single "after" run proves nothing. Compare medians and ranges over at least 3 runs.
