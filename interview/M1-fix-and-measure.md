# M1: Fix and measure

> 🚧 Draft. Only the problem log is filled in so far; the rest is written when M1 is done.

## Level N: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: Two size limits, and the outer one answers in HTML 🧱 (open, step 4)
- **Symptom:** after step 1, a 1.1 MB request through `http://inferedge.local` got `413 Request Entity Too Large` as an nginx HTML page, not the gateway's JSON error.
- **Cause:** ingress-nginx has its own default body limit of 1 MB, the same as the gateway's new `MAX_BODY_BYTES`, so nginx rejects first. Sent to the gateway directly (port-forward), the same body got `400 {"error":"request body too large"}`.
- **Fix (planned, step 4):** set the ingress limit a little above the gateway's (`nginx.ingress.kubernetes.io/proxy-body-size`), so clients always get the API's own JSON error format. Keep the gateway limit as the real one.

### Problem 2: The "no connection reuse" gap was described wrong, and fixing it fixed more than expected 🔌
- **Symptom:** the design doc said v1 had "no connection reuse" because it built a new `http.Client` per request.
- **Cause:** each new client used Go's shared default transport, so connections *were* reused, but only 2 idle ones were kept per host (`http.DefaultMaxIdleConnsPerHost = 2`). Under load, almost every request opened a new TCP connection to the worker.
- **Fix:** one shared client with up to 256 idle connections ([gateway/httpconfig.go](../gateway/httpconfig.go)), plus a test that fails if connections stop being reused.
- **Result:** at 50 RPS with batching, achieved throughput went from 18.3 [8.1 to 30.2] to 38.2 [34.8 to 42.2] RPS, with 0% failures in all 3 runs (was 45% [9% to 76%]). The M0 collapse didn't happen. Likely cause: connection churn added work exactly when the worker was saturated. Not proven yet, since the step also changed two other things ([bench/reports/m1-step1-hygiene.md](../bench/reports/m1-step1-hygiene.md)).

### Problem 3: The cache workload got slightly slower (open)
- **Symptom:** after step 1, the cache workload's p95 rose from 71 [49 to 75] ms to 82 [77 to 122] ms; the ranges don't overlap.
- **Cause:** unknown. Watching it in the next steps' runs before guessing.

### Problem 4: YAML turned a checksum into a number 🔢
- **Symptom:** a registry test with an all-zero checksum crashed with `TypeError: 'int' object is not subscriptable` instead of reporting a mismatch.
- **Cause:** YAML reads an unquoted all-digit value (`000…0`) as the integer `0`. A real SHA-256 that happened to be all digits, or looked like `1e5…`, would silently become a number.
- **Fix:** checksums must be quoted 64-character hex strings. [worker/registry.py](../worker/registry.py) rejects anything else, [model/registry_tool.py](../model/registry_tool.py) writes them quoted, and a test covers `"0"*64`, `"123"`, non-hex and `PLACEHOLDER`.
- **Result:** the test found the bug before it ever reached the worker.
