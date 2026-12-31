# M1: Fix and measure

> **One sentence:** the platform now protects itself: every request has a deadline, admission turns away what can't be finished in time, interactive traffic goes first, jobs survive a crashed worker, and alerts fire when the latency SLO burns, all measured against v1 under the same conditions.

**Status:** ✅ Done (11 steps, branches `m1-hygiene` to `m1-gate`; final build `775a4f0`)
**Reading time:** about 30 minutes. Every level ends with a ✅ check.

## 🧭 Levels

| Level | Idea | Difficulty |
|---|---|---|
| 1 | What changed, in one picture | 🟢 |
| 2 | Our sentence's journey now | 🟢 |
| 3 | The cache knows which model made each answer | 🟡 |
| 4 | Deadlines, and why they weren't enough | 🟡 |
| 5 | Admission from Little's law | 🟠 |
| 6 | Lanes and reliable jobs | 🟠 |
| 7 | Seeing it: traces and SLO alerts | 🟠 |
| 8 | Measuring on a small laptop | 🔴 |
| 9 | Problems we hit and how we fixed them ⭐ | 🔴 |
| — | Interview questions and answers | 🎯 |

## The running example 🏃

| What | Value at M1 | Where it came from |
|---|---|---|
| Endpoint | `POST /v1/embed` (`/v1/inference` still works) | [gateway/handlers.go](../gateway/handlers.go) |
| First number of the embedding | `-0.05241018161177635` (float32; v1 returned `-0.05241018128356382`) | cluster smoke test, step 3 |
| Cache entry | `cache:minilm-l6-v2:2026-12-27:1de76015...`, 1,536 bytes (v1: 8,075 bytes of JSON) | step 3, Redis `STRLEN` |
| Deadline | 500 ms by default; with `deadline_ms: 1` → `503 deadline_exceeded` in milliseconds | step 5 smoke test |
| One traced request | gateway 61.1 ms → worker `/infer` 35.7 ms → `embed` 22.6 ms (queue 14.4 ms, inference 6.8 ms) | Jaeger, step 9 |
| ONNX vs PyTorch, worker's own code | cosine 1.00000004, max difference 0.00000016 | `make parity`, M1 gate |
| **The incident** (`MAX_WAIT_MS` 10 → 500) | **caught:** `InteractiveLatencyBurnRateFast` fired after 411 s; control stayed quiet | [bench/reports/m1-gate.md](../bench/reports/m1-gate.md) |

## Level 1 of 9: What changed, in one picture 🟢

**🎯 Goal:** know the six new safety features and where they live.

```mermaid
flowchart LR
    C[Client] -->|"texts, lane, deadline_ms"| G["Go gateway<br/>limits, deadline, cache,<br/>admission per lane"]
    G -->|"traceparent, X-Deadline-Unix-Ms, lane"| W["Python worker<br/>two lanes, drops expired work"]
    G <-->|"cache:{model}:{version}:{hash}"| R[(Redis)]
    G -->|"XADD jobs:stream"| R
    R -->|"XREADGROUP / XAUTOCLAIM"| W
    G -.traces.-> J[Jaeger]
    W -.traces.-> J
    P[Prometheus<br/>SLO rules + alerts] -.scrapes.-> G
    P -.scrapes.-> W
```

| Feature | Plain words | Step |
|---|---|---|
| Deadlines | Every request has a time limit; nobody computes an answer after it | 5 |
| Admission | Only as much work goes in as can finish in time; the rest is told "busy" at once | 6 |
| Lanes | Interactive goes first; bulk still gets every 4th batch | 7 |
| Reliable jobs | A crashed worker loses no job | 8 |
| Tracing | One trace per request across both services | 9 |
| SLO alerts | A page when latency or errors burn the budget too fast | 10 |

Plus the groundwork: shared HTTP connections (step 1), an offline model registry with checksums (step 2), a versioned float32 cache (step 3) and a real `/v1/embed` API with one error format (step 4).

✅ **Check yourself:** which feature would have saved v1 at 100 RPS? *(Deadlines plus admission together: deadlines alone made it worse, see Level 4.)*

## Level 2 of 9: Our sentence's journey now 🟢

**🎯 Goal:** follow "Pump pressure dropped below threshold" through every check.

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant W as Worker
    C->>G: {"texts": ["Pump pressure dropped below threshold"]}
    G->>G: valid? (64 texts, 8 KB each) lane? deadline = now + 500 ms
    G->>R: cache:minilm-l6-v2:2026-12-27:{hash}?
    alt hit
        R-->>G: 1,536 bytes of float32
    else miss
        G->>G: enough time left? room in the interactive lane (4 texts)?
        G->>W: POST /infer + deadline + traceparent
        W->>W: interactive queue, batch, still in time? encode
        W-->>G: embedding + model name and version
        G->>R: save under that model's key
    end
    G-->>C: embeddings, cache_hits, timing, request_id = trace ID
```

✅ **Check yourself:** what does the client get if the interactive lane is full? *(`503 {"error": {"code": "overloaded"}}` with `Retry-After: 1`, in milliseconds, and the worker never sees the request.)*

## Level 3 of 9: The cache knows which model made each answer 🟡

**🎯 Goal:** understand why the key changed and where the version comes from.

- **The key names the model and version:** `cache:{model}:{version}:{hash}`. A new model version can never be served an old model's embedding.
- **The worker tells the gateway** which model answered, in every reply. The gateway doesn't keep its own copy of the version, so the two can't drift apart (Problem 6).
- **Values are float32 bytes:** 1,536 bytes instead of 8,075 bytes of JSON for our sentence. The worker returns float32 too, so a hit and a miss give exactly the same numbers (Problem 5).

✅ **Check yourself:** right after a gateway restart, does it read the cache? *(No: it doesn't know the current version until a worker answers, so it skips reads until then.)*

## Level 4 of 9: Deadlines, and why they weren't enough 🟡

**🎯 Goal:** see the surprise of the milestone.

- **Step 5 gave every request a 500 ms deadline.** Requests stopped waiting 10 seconds: everything ended in about half a second.
- **But useful work collapsed:** at 50 RPS with batching, successful requests per second fell from 30.3 to 1.9 (Problem 12). The worker still started work it couldn't finish in time, so almost every answer arrived after the gateway had given up.
- **Lesson:** a deadline protects the *client's* time. It does nothing for the *server's* time. That needs admission.

✅ **Check yourself:** why did no-batching collapse even harder? *(Every request ran at once in its own thread, so all of them slowed down together and all missed the deadline.)*

## Level 5 of 9: Admission from Little's law 🟠

**🎯 Goal:** size the limit from a measurement, not a guess.

- **Little's law:** work in flight = throughput × time each item takes. If the worker sustains 19.9 requests per second and each should take at most 0.2 s, at most 19.9 × 0.2 ≈ 4 texts should be in flight.
- **Measured with a rate sweep** ([bench/sweep.py](../bench/sweep.py)): the highest rate where it *and every lower rate* keep p95 under 200 ms. Median of 3 sweeps: 19.9 RPS.
- **Only cache misses count,** because hits never reach the worker.
- **The worker also skips work that can't finish in time,** but only when others are waiting. Without that rule, one slow cold-start batch locked the worker out (Problem 14).
- **Result:** at 50 RPS with batching, 1.1 → 30.8 successful requests per second, p95 175 ms for admitted requests.

✅ **Check yourself:** why not just keep v1's limit of 500? *(500 requests in flight means about 25 seconds of queue at 20 RPS: every one of them would miss a 500 ms deadline.)*

## Level 6 of 9: Lanes and reliable jobs 🟠

**🎯 Goal:** know how bulk work stays out of the way and never gets lost.

- **Two lanes in the worker:** interactive first; when both have work, every 4th batch is bulk's; lanes never share a batch; an interactive arrival ends a filling bulk batch at once.
- **Jobs on Redis Streams:** the gateway writes payload, job hash and stream entry in one transaction. The worker reads through a consumer group and **acknowledges only after writing the result**. A reaper takes over messages left unacknowledged too long (`XAUTOCLAIM`). A completed job is never recomputed. After 3 attempts a job goes to `jobs:dead`.
- **Kill test:** kill the worker mid-job, 10 times: **10 of 10 passed**, every job completed, and only the job in flight needed a second attempt.

✅ **Check yourself:** what if the worker dies after writing the result but before acknowledging? *(The message is delivered again, the worker sees `status: completed`, acknowledges and stops. No double work.)*

## Level 7 of 9: Seeing it: traces and SLO alerts 🟠

**🎯 Goal:** find any request's path, and get paged when users suffer.

- **Tracing:** OpenTelemetry in both services, Jaeger as the backend. The `request_id` in every response is the trace ID. Tracing every request cost 10 to 20% under overload, so the default sample ratio is 0.1 (Problem 18); at 0.1 the gate saw no measurable cost.
- **Three SLOs:** 99% of admitted interactive requests under 200 ms; 99.5% of interactive requests without a 5xx (rejections count); 99% of jobs done within 5 minutes.
- **Burn-rate alerts:** page when the budget burns 14.4x too fast over 1 hour *and* 5 minutes; ticket at 6x over 6 hours and 30 minutes. Generated from one table and unit-tested with promtool.
- **The incident is caught:** with `MAX_WAIT_MS` at 500, the fast latency alert fired after 411 s; at 10 it stayed quiet.

✅ **Check yourself:** why two windows per alert? *(The long window shows the burn is real, not a blip; the short one shows it's still happening, so the alert stops soon after a fix.)*

## Level 8 of 9: Measuring on a small laptop 🔴

**🎯 Goal:** know why the numbers can be trusted, and their limits.

- **Alternating runs (A/B):** old and new images take turns on the same stack, 3 runs each, so both see the same machine conditions. Each run's `machine.txt` records free memory.
- **Docker Compose instead of Kubernetes for benchmarks:** the Kubernetes control plane left the 7.9 GB laptop with 20 to 150 MB free (Problem 15). Compose runs the same images with the same CPU limits in about 1 GB.
- **Limits:** absolute numbers on Compose aren't comparable with the Kubernetes baseline, so the M1 gate re-ran v1's own images next to the final build. Capacity sweeps were noisy (Problem 13).

✅ **Check yourself:** why re-run v1 instead of comparing with `baseline-v1.md`? *(That baseline ran on Kubernetes with an ingress and a different machine state. Only runs from the same session on the same platform compare fairly.)*

## Level 9 of 9: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: Two size limits, and the outer one answers in HTML 🧱
- **Symptom:** after step 1, a 1.1 MB request through `http://inferedge.local` got `413 Request Entity Too Large` as an nginx HTML page, not the gateway's JSON error.
- **Cause:** ingress-nginx has its own default body limit of 1 MB, the same as the gateway's new `MAX_BODY_BYTES`, so nginx rejects first. Sent to the gateway directly (port-forward), the same body got `400 {"error":"request body too large"}`.
- **Fix (step 4):** the ingress limit is now 2 MB (`nginx.ingress.kubernetes.io/proxy-body-size: "2m"` in `deploy/k8s/ingress.yaml`; since M2 the ingress is Traefik, which has no body limit of its own, and the files were removed), above the gateway's 1 MiB, so the gateway's limit is the real one.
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

### Problem 7: The parity check didn't run the worker's own code 🧬
- **Symptom:** after step 3 changed the worker's output to float32, `make parity` still passed, but it would have passed whatever the worker did.
- **Cause:** [model/verify_parity.py](../model/verify_parity.py) has its own copy of mean pooling and normalization instead of calling `EmbeddingModel.encode`.
- **Fix (M1 gate):** [model/verify_parity.py](../model/verify_parity.py) now calls the worker's `EmbeddingModel.encode` (with `verify=False`, because a fresh export is checked before its checksums go into the registry).
- **Result:** max absolute difference from PyTorch 0.00000016, cosine 1.00000004 for our sentence.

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

### Problem 13: Measuring capacity on a laptop that was out of memory 📏
- **Symptom:** three rate sweeps on the same code gave capacities of 19.9, 15.0 and 24.9 RPS. Single rates jumped between about 200 ms and several seconds p95 from sweep to sweep, and `make check` took over 10 minutes instead of under 2.
- **Cause:** the host had as little as 21 MB free with up to 55,000 pages/s of paging (recorded in each run's `machine.txt`). The first sweep's rule also let a lucky 45 RPS count after 35 and 40 had failed, and it had no warm-up.
- **Fix so far:** the sweep warms up first and counts a rate only if every lower rate also passed, with the 200 ms latency target as its p95 bar. Admission uses the median, 19.9 RPS, giving a limit of 4 texts. The step-6 A/B benchmark is held until the machine has enough free memory.
- **Lesson:** a capacity number is only as good as the machine it was measured on; record the machine's state and treat the result as one config value to re-measure, not a constant.
- **Update (M2 step 1, 2026-12-29):** re-swept with admission lifted: 15.0, 30.0 and 15.0 RPS, median 15.0 ([bench/reports/m2-step1-recheck.md](../bench/reports/m2-step1-recheck.md)). The M1 guess that the limit of 4 was conservative was wrong: admitted requests in the gate had a p95 of 228 to 291 ms, above the 200 ms target. The limit is re-derived after M2's adaptive batcher.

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

### Problem 16: Lanes may have cost a little throughput (closed: noise)
- **Symptom:** in the alternating runs, step 7 at 50 RPS with batching had 28.0 [27.6 to 28.5] successful requests per second against step 6's 30.8 [30.1 to 32.3], and a p95 of 236 ms against 175 ms ([bench/reports/m1-step7-lanes.md](../bench/reports/m1-step7-lanes.md)).
- **Why it isn't settled:** the no-batching path, which step 7 didn't change, moved about 15 to 20% the other way between the same arms, so a gap this size can come from the machine alone.
- **Closed (M2 step 1):** step 6 and step 7 alternating, batching only: step 7 was slightly ahead this time (50 RPS: 27.8 [26.8 to 32.2] against 26.2 [25.6 to 27.6]), with overlapping ranges ([bench/reports/m2-step1-recheck.md](../bench/reports/m2-step1-recheck.md)). No cost.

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

### Problem 19: Light load without batching got a slower tail (closed: noise)
- **Symptom:** in the M1 gate, 10 RPS without batching had a p95 of 28 [13 to 60] ms on v1 and 92 [91 to 101] ms on the final build; p50 stayed at 12 to 14 ms ([bench/reports/m1-gate.md](../bench/reports/m1-gate.md)).
- **What it isn't:** step 8, before tracing, shows the same (89 ms). The default setup, batching on, went from 98 to 85 ms at 10 RPS.
- **Closed (M2 step 1):** all 8 builds from v1 to final, alternating at 10 RPS without batching: v1's own image gave 89 [82 to 93] ms this time, and the builds ranged from 41 to 98 ms with none consistently worse than v1 ([bench/reports/m2-step1-recheck.md](../bench/reports/m2-step1-recheck.md)). The gate's 28 ms for v1 was the outlier.

### Result: the M1 gate 🏁
- **What:** v1 (`53214e6`), step 8 and the final build (`775a4f0`) alternating on Docker Compose, 3 runs each ([bench/reports/m1-gate.md](../bench/reports/m1-gate.md)).
- **Overload:** p95 of successful requests 8 to 9 s → 230 to 290 ms; p95 including failures about 10 s → about 0.2 s; successful requests per second at 100 RPS 18.2 → 30.0 (batching) and 13.0 → 30.3 (no batching).
- **Costs:** at 50 RPS with batching about 8% fewer requests succeed (31.8 → 29.3) because admission rejects 41%. The gate also showed a slower tail at 10 RPS without batching, which a bisect in M2 step 1 showed to be noise (Problem 19).

### Result: the incident is caught 🚨
- **What:** the running-example incident (`MAX_WAIT_MS` 10 → 500) on the final build at 10 RPS ([bench/reports/m1-gate.md](../bench/reports/m1-gate.md)).
- **Result:** successful requests slowed to a p50 of 321 ms and 44% hit their deadline; `InteractiveLatencyBurnRateFast` went pending at 291 s and fired at 411 s. The control run at 10 ms stayed quiet for 420 s (p95 45 ms).
- **A mistake on the way:** the first control showed the alert "firing" after 10 s because Prometheus, recreated without `-V`, kept its data in an anonymous volume. That run is kept and marked invalid.


## 🗂️ Every file this milestone added or changed

| File | What it does |
|---|---|
| [gateway/httpconfig.go](../gateway/httpconfig.go) | Shared worker client, body limit, config |
| [gateway/handlers.go](../gateway/handlers.go), [gateway/apierror.go](../gateway/apierror.go) | `/v1/embed`, the v1 alias, one error format |
| [gateway/cache.go](../gateway/cache.go) | Versioned float32 cache |
| [gateway/deadline.go](../gateway/deadline.go), [gateway/admission.go](../gateway/admission.go), [gateway/lanes.go](../gateway/lanes.go) | Deadlines, Little's-law admission, lanes |
| [gateway/jobs.go](../gateway/jobs.go) | Jobs on Redis Streams |
| [gateway/tracing.go](../gateway/tracing.go), [gateway/slo.go](../gateway/slo.go) | Tracing and SLI metrics |
| [worker/batcher.py](../worker/batcher.py), [worker/deadline.py](../worker/deadline.py) | Two lanes, dropping work that can't finish |
| [worker/jobs.py](../worker/jobs.py) | Consumer group, reaper, dead letters |
| [worker/registry.py](../worker/registry.py), [models/registry.yaml](../models/registry.yaml), [model/registry_tool.py](../model/registry_tool.py) | Model registry with checksums |
| [worker/tracing.py](../worker/tracing.py), [worker/metrics.py](../worker/metrics.py) | Tracing and new metrics |
| [model/export_onnx.py](../model/export_onnx.py), [model/verify_parity.py](../model/verify_parity.py) | Pinned export; parity on the worker's own code |
| [prometheus/rules/](../prometheus/rules/) | SLO rules, their generator and promtool tests |
| `deploy/k8s/` (removed after M2; now [charts/inferedge](../charts/inferedge/)) | Config for every new setting, Jaeger, Prometheus rules, ingress body size |
| [docker-compose.yml](../docker-compose.yml) | Tagged images, CPU limits, Jaeger, rules |
| [bench/](../bench/) | Compose mode, A/B script, sweep, job kill test, incident check, memory in `machine.txt` |
| [bench/reports/](../bench/reports/) | Every run, one report per step, [m1-gate.md](../bench/reports/m1-gate.md) |

## 🎯 Interview questions and answers

**Q:** What was the most surprising result of M1?
**A:** Adding deadlines made overload worse. At 50 RPS, successful requests per second fell from 30 to 2: every request ended quickly, but the worker kept starting work it couldn't finish in time. Deadlines protect the client's time; admission protects the server's. With admission sized from measured capacity, the same load gave 30.8 successful requests per second with a 175 ms p95.

**Q:** How did you choose the admission limit?
**A:** Little's law: in-flight = throughput × latency target. I measured sustainable throughput with a rate sweep, counting the highest rate where it and every lower rate kept p95 under 200 ms, and took the median of three sweeps: 19.9 RPS, so 4 texts in flight. It's probably conservative because the laptop was short of memory during the sweeps, so it's a single config value to re-measure, not a constant.

**Q:** How do you know jobs aren't lost?
**A:** Workers acknowledge a stream message only after writing the result, a reaper reclaims messages left pending, and results are keyed by job ID so a second delivery does no harm. I tested it by killing the worker mid-job 10 times: every job completed every time.

**Q:** Did M1 make anything worse?
**A:** One thing: at 50 RPS with batching, about 8% fewer requests succeed than in v1, because admission rejects 41% to keep admitted ones near 230 ms instead of 8.8 seconds. The gate also showed a slower light-load tail, but when I bisected it across all 8 builds, v1's own image was just as slow in another session: it was noise. I keep both the claim and the correction in the docs.

**Q:** Why did you move benchmarks from Kubernetes to Docker Compose?
**A:** The laptop has 7.9 GB, and with the Kubernetes control plane running it had 20 to 150 MB free and paged heavily; three capacity sweeps of the same code gave 15.0, 19.9 and 24.9 RPS. Compose runs the same images with the same CPU limits in about 1 GB. I kept every comparison fair by alternating builds in one session, and for the final gate I rebuilt v1 from its commit and ran it next to the final build.

**Q:** How would you know if someone broke the batching config in production?
**A:** I tested exactly that: with `MAX_WAIT_MS` raised from 10 to 500, the fast latency burn-rate alert fired after about 7 minutes, and with 10 it stayed quiet. In M4, Autopilot starts from that alert.

## 📝 Q&A log (added when you ask about this milestone)

*(empty so far)*
