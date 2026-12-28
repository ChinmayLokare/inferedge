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
- **Fix:** not yet. Planned: report the error rate next to the percentiles.
