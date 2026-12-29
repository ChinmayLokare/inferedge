# M1: Fix and measure

> 🚧 Draft. Only the problem log is filled in so far; the rest is written when M1 is done.

## Level N: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: Two size limits, and the outer one answers in HTML 🧱
- **Symptom:** after step 1, a 1.1 MB request through `http://inferedge.local` got `413 Request Entity Too Large` as an nginx HTML page, not the gateway's JSON error.
- **Cause:** ingress-nginx has its own default body limit of 1 MB, the same as the gateway's new `MAX_BODY_BYTES`, so nginx rejects first. Sent to the gateway directly (port-forward), the same body got `400 {"error":"request body too large"}`.
- **Fix (step 4):** the ingress limit is now 2 MB (`nginx.ingress.kubernetes.io/proxy-body-size: "2m"` in [deploy/k8s/ingress.yaml](../deploy/k8s/ingress.yaml)), above the gateway's 1 MiB, so the gateway's limit is the real one.
- **Result:** a 1.1 MB body through `inferedge.local` now gets `400 {"error":{"code":"body_too_large",...}}` as JSON. A 3 MB body still gets nginx's HTML 413: some outer limit always exists, and it answers in its own format. Making nginx answer in JSON needs custom error pages, left for the M2 ingress replacement.

### Problem 2: The "no connection reuse" gap was described wrong, and fixing it fixed more than expected 🔌
- **Symptom:** the design doc said v1 had "no connection reuse" because it built a new `http.Client` per request.
- **Cause:** each new client used Go's shared default transport, so connections *were* reused, but only 2 idle ones were kept per host (`http.DefaultMaxIdleConnsPerHost = 2`). Under load, almost every request opened a new TCP connection to the worker.
- **Fix:** one shared client with up to 256 idle connections ([gateway/httpconfig.go](../gateway/httpconfig.go)), plus a test that fails if connections stop being reused.
- **Result:** at 50 RPS with batching, achieved throughput went from 18.3 [8.1 to 30.2] to 38.2 [34.8 to 42.2] RPS, with 0% failures in all 3 runs (was 45% [9% to 76%]). The M0 collapse didn't happen. Likely cause: connection churn added work exactly when the worker was saturated. Not proven yet, since the step also changed two other things ([bench/reports/m1-step1-hygiene.md](../bench/reports/m1-step1-hygiene.md)).

### Problem 3: The cache workload got slightly slower (closed: noise)
- **Symptom:** after step 1, the cache workload's p95 rose from 71 [49 to 75] ms to 82 [77 to 122] ms; the ranges don't overlap.
- **Cause:** unknown. Watching it in the next steps' runs before guessing.
- **Update (step 3):** step 1 re-run on 2026-12-28 gives 85 [60 to 91] ms, close to its first 82, and step 3 gives 87 [56 to 132] ms ([bench/reports/m1-step3-cache-key.md](../bench/reports/m1-step3-cache-key.md)). The baseline's 71 was not re-run, so whether step 1 changed it is still unknown.
- **Closed (step 4):** step 3 measured again gives 72 [63 to 80] ms and step 4 gives 61 [55 to 128] ms ([bench/reports/m1-step4-embed-api.md](../bench/reports/m1-step4-embed-api.md)). Across steps 1 to 4 the medians range from 61 to 87 ms and single runs from 55 to 132 ms; the baseline's 71 is inside that. No regression; the first comparison was noise between two sets of 3 runs.

### Problem 4: YAML turned a checksum into a number 🔢
- **Symptom:** a registry test with an all-zero checksum crashed with `TypeError: 'int' object is not subscriptable` instead of reporting a mismatch.
- **Cause:** YAML reads an unquoted all-digit value (`000…0`) as the integer `0`. A real SHA-256 that happened to be all digits, or looked like `1e5…`, would silently become a number.
- **Fix:** checksums must be quoted 64-character hex strings. [worker/registry.py](../worker/registry.py) rejects anything else, [model/registry_tool.py](../model/registry_tool.py) writes them quoted, and a test covers `"0"*64`, `"123"`, non-hex and `PLACEHOLDER`.
- **Result:** the test found the bug before it ever reached the worker.

### Problem 5: A float32 cache would have changed the numbers on a hit 🎯
- **Symptom:** while planning the float32 cache (step 3), the worker turned out to return float64 embeddings. The first value for our sentence was `-0.05241018128356382`; stored as float32 it would come back as `-0.05241018161177635`.
- **Cause:** ONNX Runtime computes in float32, but the mean-pooling step multiplies by an int64 mask, and numpy upcasts the result to float64. The extra digits are not real precision.
- **Fix:** the worker casts its output to float32 ([worker/model.py](../worker/model.py)), so a miss and a hit return identical numbers. The worker's output is still within 0.00000013 of PyTorch (parity threshold 0.0001).
- **Result:** an integration test sends our sentence twice through the gateway with a real Redis and checks every value of the hit equals the miss. On the cluster, both return `-0.05241018161177635`.

### Problem 6: Where should the gateway get the model version? 🧭
- **Symptom:** the new key `cache:{model}:{version}:{hash}` needs the version before the gateway calls the worker, but only the worker knows which model it loaded.
- **Options:** (a) put `MODEL_VERSION` in the gateway's ConfigMap, (b) bake `models/registry.yaml` into the gateway image, (c) have the worker report it. With (a) or (b), a gateway that is one version behind the workers would keep serving embeddings cached for the old model, the exact bug the version is there to prevent.
- **Fix:** (c). Every `/infer` response carries `model`, `model_version` and `normalization`. The gateway writes under the version that produced the value and reads under the last version a worker reported. Before the first response after a restart, reads are skipped (`inferedge_cache_skipped_total{reason="model_unknown"}`). An unknown normalization rule, or an old worker that reports nothing, means no caching rather than a wrong key.
- **Result:** a test stores a v1 entry, switches the reported version to v2 and checks the v1 entry is not served. Removing the version from the key makes three tests fail (checked by mutation).

### Problem 7: The parity check doesn't run the worker's own code (open)
- **Symptom:** after step 3 changed the worker's output to float32, `make parity` still passed, but it would have passed whatever the worker did.
- **Cause:** [model/verify_parity.py](../model/verify_parity.py) has its own copy of mean pooling and normalization instead of calling `EmbeddingModel.encode`.
- **Fix (planned):** make the parity check call the worker's `encode`, so the gate tests what is served. Checked by hand for step 3: max difference from PyTorch 0.00000013.

### Problem 8: The machine ran out of memory, and the benchmark blamed the code 🧠
- **Symptom:** step 3's first 3 runs were slower everywhere: at 50 RPS with batching, achieved throughput fell from 38.2 to 21.3 RPS with 36% failed, and even 10 RPS got slower. The cache change can't slow down light load.
- **Cause:** the laptop was out of memory. Right after the runs Windows showed about 245 MB available, 3.2 GB in memory compression and about 25,000 pages/s of paging. Nothing in `machine.txt` recorded this, so step 1's runs couldn't be compared on it.
- **Fix:** the benchmark now records free memory and paging at the start and end of each run ([bench/benchmark.py](../bench/benchmark.py) `host_memory`). Step 1 and step 3 were then re-run alternating (step 1, step 3, step 1, …) on the same cluster, with `BENCH_DEPLOYED_COMMIT` naming the deployed commit.
- **Result:** no measurable change from step 3; every range overlaps (50 RPS batching: 34.8 [15.7 to 36.9] vs 36.3 [35.6 to 42.0] RPS). The first runs are kept, marked as not used. Lesson: check free memory before a benchmark, and compare against a control run under the same conditions instead of an old run.

### Problem 9: The worker silently dropped blank texts, which would have shifted results 🔀
- **Symptom:** found while building `/v1/embed` (step 4). The worker's `/infer` removed blank texts before embedding: `["pump", " ", "fan"]` gave 2 results.
- **Cause:** v1 only ever sent one text, so dropping a blank meant an empty request, which it rejected. With a list, the gateway matches results to texts by position, so a dropped blank would move `fan`'s embedding into the blank's place without any error.
- **Fix:** the gateway rejects blank texts (`400 invalid_input`, naming the index) before calling the worker, and the worker now rejects them too instead of dropping them. The gateway also checks that it got exactly one result per text it sent (`502 worker_error`).
- **Result:** tests cover a blank among other texts on both sides, and a worker that returns too few results.

### Problem 10: A test that couldn't fail 🧪
- **Symptom:** the first mixed hit-and-miss test passed even after breaking the code on purpose (putting each worker result at its position in the worker call instead of its position in the request).
- **Cause:** in the test the only miss was the first text, where both positions are 0.
- **Fix:** the miss is now second, after a hit. The same broken code now fails with `embeddings out of order: [[31 0] []]`.
- **Lesson:** break the code on purpose once for each new test that guards something subtle; a test that passes on broken code proves nothing.

### Problem 11: A broken check made a test hang instead of fail ⏳
- **Symptom:** to check the step-5 tests, I switched off the worker's deadline check on purpose. The test run never finished.
- **Cause:** an endpoint test used a batcher that was never started. With deadlines working, the expired request is dropped before it is queued, so nothing waits. With the check broken, the request was queued and waited forever on a batcher that never ran.
- **Fix:** the endpoint test covers only the non-batching path; the batcher's own tests cover batching, and they wrap each wait in `asyncio.wait_for(..., 2)`. With the check broken, 2 tests now fail in under 7 seconds.
- **Lesson:** a test for "this must not wait" needs its own time limit, or a regression shows up as a stuck CI job instead of a failure.

### Problem 12: Deadlines alone turned overload into a collapse 📉 (fixed by step 6)
- **Symptom:** after step 5, at 50 RPS with batching, successful requests per second fell from 30.3 [18.9 to 33.5] to 1.9 [1.6 to 2.8], and 96% failed (was 9%). Every request did end within about 0.5 s instead of 10 s ([bench/reports/m1-step5-deadlines.md](../bench/reports/m1-step5-deadlines.md)).
- **Cause:** the worker only dropped a request whose deadline had already passed when inference would start. Under overload, queue wait plus a batch's inference time exceeds 500 ms, so almost every request it computed finished after the gateway had given up: all of the work, none of the value. Without batching it was worse: every request ran at once in its own thread and all of them missed the deadline together.
- **Lesson:** a deadline bounds how long a client waits; it doesn't stop the server from doing useless work. You need admission (limit what is in flight to what can finish in time) alongside it.
- **Fix:** step 6.
- **Result (step 6, on Docker Compose):** at 50 RPS with batching, successful requests per second went from 1.1 [1.0 to 3.3] back to 30.8 [30.1 to 32.3], with a p95 of 175 ms for admitted requests; at 100 RPS from 0.1 to 31.4 ([bench/reports/m1-step6-capacity-admission.md](../bench/reports/m1-step6-capacity-admission.md)).

### Problem 13: Measuring capacity on a laptop that was out of memory 📏 (open)
- **Symptom:** three rate sweeps on the same code gave capacities of 19.9, 15.0 and 24.9 RPS. Single rates jumped between about 200 ms and several seconds p95 from sweep to sweep, and `make check` took over 10 minutes instead of under 2.
- **Cause:** the host had as little as 21 MB free with up to 55,000 pages/s of paging (recorded in each run's `machine.txt`). The first sweep's rule also let a lucky 45 RPS count after 35 and 40 had failed, and it had no warm-up.
- **Fix so far:** the sweep warms up first and counts a rate only if every lower rate also passed, with the 200 ms latency target as its p95 bar. Admission uses the median, 19.9 RPS, giving a limit of 4 texts. The step-6 A/B benchmark is held until the machine has enough free memory.
- **Lesson:** a capacity number is only as good as the machine it was measured on; record the machine's state and treat the result as one config value to re-measure, not a constant.

### Problem 14: The worker locked itself out 🔒
- **Symptom:** right after deploying step 6, every request with the default 500 ms deadline got `503 deadline_exceeded` within 30 to 85 ms, even one at a time with nothing in flight. A 5 s deadline worked.
- **Cause:** the worker's running estimate of batch time started from the first two batches after a restart, which took 3.66 s together on a host short of memory (cold start). With an estimate of about 1.8 s, every 500 ms request was dropped as `too_late`. Dropped requests never run a batch, so the estimate never came down: a feedback loop with no way out. The unit tests only checked that a high estimate drops work, never that the worker recovers.
- **Fix:** skip "too late" work only when other requests are waiting, because skipping exists to make room for them. With an empty queue the batch runs, costs nothing else, and corrects the estimate. The worker also warms the model up at startup, so cold-start time never enters the estimate.
- **Result:** a regression test sets the estimate to 10 s and checks that a 500 ms request still succeeds and the estimate falls; it fails on the old rule.
- **Lesson:** any estimate that decides whether work runs must still be fed when it's wrong, or one bad sample can switch the system off.

### Problem 15: Kubernetes itself didn't fit in memory 🐳
- **Symptom:** from step 5 on, the laptop (7.9 GB) had 20 to 150 MB free with Kubernetes running, paging up to 55,000 pages/s. Sweeps were noisy (Problem 13) and `make check` took over 10 minutes.
- **Cause:** Docker Desktop's WSL 2 VM may use half the RAM by default (3.9 GB), and the Kubernetes control plane and ingress controller ran inside it next to the four InferEdge containers, which together use about 260 MB.
- **Fix:** benchmarks run on Docker Compose with the same images and the same CPU and memory limits as the manifests (`BENCH_PLATFORM=compose`, [bench/ab_compose.sh](../bench/ab_compose.sh)). Kubernetes is switched off in Docker Desktop while benchmarking, and `%USERPROFILE%\.wslconfig` caps the VM at 3 GB and returns unused memory to Windows. Every comparison is still A/B on the same platform at the same time.
- **Result:** the VM went from about 3.8 GB to about 1.1 GB, and free host memory at the start of runs from about 100 MB to about 700 MB, with paging near zero when idle.
- **Trade-off:** compose has no ingress and no kube-proxy, so absolute numbers aren't comparable with the Kubernetes baseline. The M1 gate re-runs v1's images on compose next to the final build instead of reusing `baseline-v1.md`.

### Problem 16: Lanes may have cost a little throughput (open)
- **Symptom:** in the alternating runs, step 7 at 50 RPS with batching had 28.0 [27.6 to 28.5] successful requests per second against step 6's 30.8 [30.1 to 32.3], and a p95 of 236 ms against 175 ms ([bench/reports/m1-step7-lanes.md](../bench/reports/m1-step7-lanes.md)).
- **Why it isn't settled:** the no-batching path, which step 7 didn't change, moved about 15 to 20% the other way between the same arms, so a gap this size can come from the machine alone.
- **Next:** re-measured at the M1 gate; if it holds, profile the batcher loop (a timed `asyncio.wait_for` per wait and an event instead of `asyncio.Queue`).

### Problem 17: A test raced a real worker for its own job 🏁
- **Symptom:** after step 8, the gateway's job integration test failed with `status running, attempts 1` where it expected a fresh `queued` job.
- **Cause:** the test ran against the Compose Redis, and the real worker was reading the same `jobs:stream`. It took the test's job within milliseconds.
- **Fix:** the stream name is a variable, and the test writes to its own `jobs:stream:test:<id>`, which no worker reads.
- **Lesson:** an integration test that shares infrastructure with a running system must not share its queues.

### Result: the job kill test passed 10 out of 10 💪
- **What:** kill the worker while a job is running, start it again, and check that every job still completes ([bench/reports/m1-step8-jobs.md](../bench/reports/m1-step8-jobs.md)).
- **Result:** 10 of 10 passed; in each, exactly one job needed a second attempt, and all 8 finished 6.7 to 12.9 s after the kill (5 s reclaim time).

### Result: one trace across both services for the running example 🔍
- **What:** `POST /v1/embed` with "Pump pressure dropped below threshold" on Docker Compose with Jaeger, 2026-12-29. The response's `request_id` (`9cbed32035e07f5d76e9f17e47162a9d`) is the trace ID, and `GET /api/traces/<id>` on Jaeger returned the trace.
- **Spans:** gateway `POST /v1/embed` 61.1 ms (1 text, 1 cache miss) → gateway client call 47.0 ms → worker `POST /infer` 35.7 ms → worker `embed` 22.6 ms (batch of 1, queue wait 14.4 ms, inference 6.8 ms). Jaeger used about 20 MB.

### Problem 18: Tracing every request cost 10 to 20% under overload 🐢
- **Symptom:** with every request traced, the alternating runs against step 8 showed fewer successful requests under overload (50 RPS without batching: 26.7 [24.1 to 29.6] → 21.4 [20.3 to 23.5] per second; 100 RPS with batching: 31.8 → 27.3) and higher latency (cache workload p95 69 → 92 ms), all with ranges that don't overlap ([bench/reports/m1-step9-tracing.md](../bench/reports/m1-step9-tracing.md)).
- **Cause:** creating, recording and exporting spans takes CPU, and the gateway has 0.5 CPU and the worker 1.5.
- **Fix:** the default `TRACE_SAMPLE_RATIO` is 0.1. Trace context still flows on every request, so any sampled request shows the full path. The M1 gate measures what remains.
- **Lesson:** observability has a cost, and it has to be measured like any other change.

### Result: SLO rules tested before they ever fire 🚨
- **What:** 12 recording rules and 6 multiwindow burn-rate alerts for the three SLOs, generated from one table and tested with promtool on made-up series: a latency SLO burning at 100x fires the fast alert; a healthy series fires nothing; 10% 5xx fires the availability alert; 10% slow jobs fires the slow alert but not the fast one.
- **Checked by breaking it:** raising the fast latency threshold from 14.4x to 200x made its test fail. On the compose stack, Prometheus loaded both rule groups and the new SLI metrics appeared.
