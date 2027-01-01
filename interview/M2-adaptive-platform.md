# M2: Adaptive platform

> **One sentence:** under the same overload one worker now completes two to three times as many requests as at M1 (capacity measured at 99.9 instead of about 20 requests per second), because measurement found the real bottleneck (ONNX Runtime threads fighting a CPU limit); the platform added gRPC, a reranker and a small LLM, runs on Kubernetes in a third of the memory, scales workers on demand, and rolls back a bad worker version by itself.

**Status:** ✅ Done (12 steps planned, 11 built, branches `m2-recheck` to `m2-gate`; step 4 dropped by measurement, ADR-0011)
**Reading time:** about 30 minutes. Every level ends with a ✅ check.

## 🧭 Levels

| Level | Idea | Difficulty |
|---|---|---|
| 1 | What changed, in one picture | 🟢 |
| 2 | Our sentence's journey now | 🟢 |
| 3 | The biggest win was a thread count | 🟡 |
| 4 | Why "don't wait" beat adaptive batching | 🟡 |
| 5 | More models: a reranker and a small LLM | 🟠 |
| 6 | Kubernetes again: k3d, Helm, KEDA | 🟠 |
| 7 | Safe rollouts and a load test in CI | 🔴 |
| 8 | Problems we hit and how we fixed them ⭐ | 🔴 |
| — | Interview questions and answers | 🎯 |

## The running example 🏃

| What | Value at M2 | Where it came from |
|---|---|---|
| Endpoint | `POST /v1/embed`, gateway → worker over gRPC | [gateway/grpcclient.go](../gateway/grpcclient.go) |
| First number of the embedding | `-0.05241018161177635`, unchanged from M1, through Traefik on k3d | k3d smoke test, step 9 |
| ONNX vs PyTorch | max difference 0.00000016 (MiniLM); reranker 0.0000048, same ranking | `make model-embed`, step 11 |
| Load the platform now carries | 50 RPS with 0% errors and p95 49 ms (M1: 25 successful/s, 49.6% errors, 277 ms) | [bench/reports/m2-gate.md](../bench/reports/m2-gate.md) |
| **The incident** (`MAX_WAIT_MS` 0 → 500) | **stopped before production:** as a canary it was rolled back 61 s after starting; in CI's k6 smoke test it breaks all three thresholds | [m2-step10-canary.md](../bench/reports/m2-step10-canary.md), [m2-step11-k6-ci.md](../bench/reports/m2-step11-k6-ci.md) |

## Level 1 of 8: What changed, in one picture 🟢

**🎯 Goal:** know the new pieces and where they run.

```mermaid
flowchart LR
    C[Client] --> T["Traefik (k3s)"] --> G["Go gateway<br/>admission x ready workers"]
    G -->|"gRPC, round_robin"| W1["worker 1<br/>MiniLM + reranker"]
    G -->|"gRPC, round_robin"| W2["worker 2..4<br/>(KEDA)"]
    G -->|"SSE proxy"| L["llama.cpp<br/>SmolLM2-360M"]
    G <--> R[(Redis)]
    P[Prometheus] -.pod discovery.-> W1
    K[KEDA] -.offered texts/s, job lag.-> W2
    A["Argo CD (core)<br/>+ Argo Rollouts"] -.canary + analysis.-> W1
```

| Feature | Plain words | Step |
|---|---|---|
| Thread fix | One ONNX Runtime thread per worker, not eight fighting over 1.5 CPUs | 2 |
| No wait before a batch | Batches form on their own under load; waiting only idles the worker | 3 |
| gRPC | Typed contract and real deadlines between gateway and worker | 5 |
| Reranker | `POST /v1/rerank`, a second model through the registry | 6 |
| Small LLM | `POST /v1/generate`, streamed, with its own admission gate | 7 |
| k3d + Helm | Kubernetes in 1.5 GB instead of about 3.8 GB | 8 |
| KEDA | 1 to 4 workers, on offered load and job backlog | 9 |
| Canary | A bad worker version is rolled back by an analysis | 10 |
| k6 in CI | Every push runs a short load test with pass/fail thresholds | 11 |

✅ **Check yourself:** which one change moved the numbers most? *(The thread fix: it is most of the M1 → M2 difference, Level 3.)*

## Level 2 of 8: Our sentence's journey now 🟢

**🎯 Goal:** follow "Pump pressure dropped below threshold" on k3d.

1. Traefik routes `inferedge.local` to the gateway.
2. The gateway checks the cache (`cache:minilm-l6-v2:2026-12-27:…`). On a miss, admission counts the text as **offered load** (`inferedge_offered_texts_total`, which KEDA watches) and admits it if fewer than 10 texts per ready worker are in flight.
3. The gateway calls `Infer` over gRPC with the 500 ms deadline as the gRPC deadline; `round_robin` picks the next worker pod.
4. The worker's batcher runs it at once (no wait) with whatever else queued while it was busy; one ONNX Runtime thread computes it.
5. The answer returns over gRPC; the gateway stores it and replies. First number: `-0.05241018161177635`.

✅ **Check yourself:** what happens to this request when two workers are ready? *(The gateway's limit doubles to 20 and `round_robin` alternates pods; Problem 5 is why both needed changing.)*

## Level 3 of 8: The biggest win was a thread count 🟡

**🎯 Goal:** understand M2 Problem 1, the change behind most of the gain.

- The worker container may use 1.5 CPUs, but it sees all 8 of the host's cores. ONNX Runtime starts one thread per core, so 8 threads used the CPU quota up early in each 100 ms period, and the kernel paused the container until the next one.
- One setting, `ORT_INTRA_OP_THREADS=1`, removed the throttling: a batch of 16 went from 101 to 55 ms, and one worker's measured capacity from about 20 to 99.9 requests per second.
- Little's law then let admission rise from 4 to 10 texts in flight, with a 100 ms average budget (half the 200 ms SLO; Problem 3).
- **Gate result:** at 50 RPS with batching, M1 served 25.0 successful requests per second with 49.6% errors; M2 serves 50.0 with 0% and a p95 of 49 ms ([bench/reports/m2-gate.md](../bench/reports/m2-gate.md)).

✅ **Check yourself:** why didn't the library notice the CPU limit? *(It sizes its pool from the core count the container sees, and a CPU quota doesn't hide cores.)*

## Level 4 of 8: Why "don't wait" beat adaptive batching 🟡

**🎯 Goal:** know why the design's gate wasn't met, and why that's fine.

- The design's gate: adaptive batching must match or beat the best fixed wait at every load. Measured, the best fixed wait was **0 ms** at 10, 50 and 100 RPS.
- Under load, requests queue while a batch runs, so batches form without waiting (8.7 texts at 100 RPS). After the thread fix a text costs about 3.8 ms from a batch of 5 on, so bigger batches save almost nothing, and any wait leaves the worker idle.
- The adaptive rule lost; a version that waits only when the worker is busy matched within the ranges but was lower at 100 RPS. ADR-0011: no wait by default, adaptive kept as an option, the feedback controller (step 4) dropped. The reranker, re-tested in step 6, came out the same.

✅ **Check yourself:** when would waiting pay? *(When a bigger batch is much cheaper per item, as for heavier models: that's why the option stays.)*

## Level 5 of 8: More models: a reranker and a small LLM 🟠

**🎯 Goal:** see how two very different models fit the same platform.

- **Reranker** (`ms-marco-minilm-l6`): a cross-encoder in the same worker, through the same registry, export and parity gate. About 6.5 requests per second with 10 passages each, p95 about 165 ms; admission counts each passage.
- **Small LLM** (SmolLM2-360M Q8 on llama.cpp): chosen by measuring three candidates with unique prompts (Problem 4). Streamed as server-sent events through the gateway with its own gate of 4 streams; one stream gets 30 to 36 tokens/s, four get about 20 each, a fifth is told "busy" at once.

✅ **Check yourself:** why does the LLM have its own admission gate? *(A stream holds a slot for seconds, not milliseconds; sharing the embedding gate would starve one or the other.)*

## Level 6 of 8: Kubernetes again: k3d, Helm, KEDA 🟠

**🎯 Goal:** know how scaling was made to actually help.

- **k3d** (k3s in Docker) runs the whole M2 stack in a 1.51 GiB node; Docker Desktop's Kubernetes needed about 3.8 GB for v1 alone (ADR-0012). One Helm chart, `charts/inferedge`, replaces the old manifests.
- **Before KEDA could help, three parts had to count workers** (Problem 5): gRPC `round_robin` over a headless Service, an admission limit multiplied by ready workers, and Prometheus discovering every pod.
- **KEDA scales on offered texts per second** (70 per worker) and on Redis Streams lag, not queue depth, which stays near 1 under admission and would flap (Problem 6). Demo: 1 → 2 workers under 100 RPS, back to 1 after 60 s idle, 4 for a burst of 300 jobs.
- **Dilution:** at 100 RPS the average batch falls from 2.74 texts (1 worker) to 1.18 (2) and about 1.0 (4); load splits exactly evenly ([bench/reports/m2-step9-keda.md](../bench/reports/m2-step9-keda.md)).

✅ **Check yourself:** why scale on offered load rather than queue depth? *(Adding a worker empties the queue, so a queue signal removes the worker again; offered load doesn't change when workers change.)*

## Level 7 of 8: Safe rollouts and a load test in CI 🔴

**🎯 Goal:** see the two gates that keep the running-example incident out.

- **Canary:** the worker is an Argo Rollouts `Rollout`, synced from git by Argo CD in core mode. An analysis checks only the canary pods: traffic at least 1 request/s (so "no data" can't pass), deadline drops at most 5%, p95 queue wait at most 100 ms. A harmless change was promoted; `MAX_WAIT_MS=500` was rolled back 61 s after it started ([bench/reports/m2-step10-canary.md](../bench/reports/m2-step10-canary.md)).
- **k6 in CI:** every push exports the models with their parity gates, starts Compose and sends 20 RPS for 30 s; p95 over 200 ms, 1% failures or bad responses fail the build. Locally the normal worker gives p95 38 ms; `MAX_WAIT_MS=500` breaks all three thresholds ([bench/reports/m2-step11-k6-ci.md](../bench/reports/m2-step11-k6-ci.md)).
- **What a canary can't do here:** without a traffic router a weight is a pod ratio, so with one stable pod both 10% and 50% mean one canary pod.

✅ **Check yourself:** which gate catches the incident first? *(CI, before merge; the canary is the second line if a bad setting reaches the cluster.)*

## Level 8 of 8: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: Eight threads in a 1.5-CPU box 🧵
- **Symptom:** measuring inference time per batch size (step 2) gave erratic numbers: one text took 5.3 ms at the median but 70.2 ms at p90, and batches of 4 were faster than batches of 3 ([bench/reports/2026-12-29-775a4f0-batchtable-r1](../bench/reports/2026-12-29-775a4f0-batchtable-r1/summary.txt)).
- **Cause:** the worker container is limited to 1.5 CPUs (150 ms of CPU per 100 ms period), but it sees all 8 of the host's logical CPUs, and ONNX Runtime starts one thread per core by default. Its threads used the quota up early in each period, and the kernel then paused the container until the next period. In 40 calls with batches of 16 the container was throttled in 47 periods.
- **Fix:** `ORT_INTRA_OP_THREADS` (default 1) sets ONNX Runtime's thread count ([worker/model.py](../worker/model.py)).
- **Result:** in the same container, one text went from 15.7 ms median and 79.3 ms p90 to 5.4 and 6.1 ms, and a batch of 16 from 101.2 / 188.1 ms to 54.7 / 80.5 ms, with zero throttled periods. The new batch table grows smoothly from 9.4 ms for 1 text to 55.9 ms for 16.
- **Lesson:** a container's CPU limit is invisible to libraries that size thread pools from the core count. This sat under every M0 and M1 benchmark, and probably explains the light-load tail of about 90 ms seen throughout M1.
- **End to end** (final M1 build against the fix, alternating on compose, 3 runs each; [bench/reports/m2-step2-batch-table.md](../bench/reports/m2-step2-batch-table.md)): at 50 RPS with batching, successful requests per second went from 25.1 to 49.8 and p95 from 271 to 53 ms, with failures from 49% to 0.3%; at 100 RPS without batching from 25.6 to 90.4 per second. The light-load p95 fell from about 95 to 40 to 50 ms.
- **New puzzle:** without batching the worker now beats batching at 100 RPS (90.4 against 62.3); the admission limit of 4, measured while throttled, keeps batches small. Step 3 has to deal with it.

### Problem 2: The adaptive batcher lost to "don't wait" 🏳️
- **Symptom:** the step 3 gate compares adaptive batching with the best fixed wait. The best fixed wait turned out to be 0 ms at 10, 50 and 100 RPS, and the design's adaptive rule lost to it: at 50 RPS p95 85 ms against 39 ms, at 100 RPS 56.5 successful requests per second against 90.5 ([bench/reports/m2-step3-adaptive-batcher.md](../bench/reports/m2-step3-adaptive-batcher.md)).
- **Cause:** the rule waits whenever another arrival is expected, but waiting leaves the worker idle. Under load, requests queue up while the current batch runs, so batches form on their own (8.7 texts at 100 RPS with no wait). After the thread fix, the cost per text is about 3.8 ms from a batch of 5 on, so a bigger batch saves almost nothing.
- **Second try:** wait only when the worker was busy at least 80% of the last second. That matched 0 ms within the ranges but was 14% lower at 100 RPS, because saturation is exactly when it waits.
- **Decision (ADR-0011):** no wait by default; the adaptive policy stays as an option for heavier models, to be re-tested with the reranker. Step 4 (a feedback controller) was dropped: nothing to win for this model.
- **Lesson:** measure the baseline before building the clever version. The gate's "best fixed setting" was the surprise, and it decided the design.

### Problem 3: A higher admission limit broke the unbatched mode 🧯
- **Symptom:** step 3 raised the admission limit from 4 to 20 (capacity 99.9 RPS x 0.2 s). Against step 2's settings, unbatched mode collapsed: at 50 RPS successful requests per second fell from 48.9 to 15.3 with 69% failing, and at 100 RPS from 48.8 to 7.2. With batching, the p95 at 50 RPS rose from 64 to 239 ms ([bench/reports/m2-step3-adaptive-batcher.md](../bench/reports/m2-step3-adaptive-batcher.md)).
- **Cause 1:** without batching the worker runs each request in its own thread. Twenty at once on 1.5 CPUs slowed every one of them past the 500 ms deadline: M1 Problem 12 again, inside the worker.
- **Cause 2:** Little's law with the latency *target* as the time per request lets the queue fill the whole target, so the p95 lands above it. The 200 ms SLO is for p99.
- **Fix:** the worker runs at most `WORKER_ENCODE_CONCURRENCY` (2) unbatched encodes at once and checks the deadline after waiting for a slot; admission uses an average-latency budget of 100 ms (half the SLO), so the limit is 10.
- **Result:** against step 2's settings, unbatched 50 RPS went back to 49.7 successful per second (step 2: 48.9) and 100 RPS to 52.3 (41.6); batched rows overlap step 2 ([bench/reports/m2-step3-adaptive-batcher.md](../bench/reports/m2-step3-adaptive-batcher.md)).

### Problem 5: Three parts assumed exactly one worker 1️⃣
- **Symptom:** before adding KEDA (step 9), reading the code showed that a second worker pod would get no traffic and wouldn't be seen.
- **Cause:** (1) gRPC keeps one HTTP/2 connection, and through a normal Service that connection lands on one pod for good. (2) The gateway's interactive admission limit was fixed at one worker's 10 texts, so four workers would still be capped at one worker's share. (3) Prometheus scraped `worker:8000`, which reaches one random pod per scrape.
- **Fix:** a headless `worker-headless` Service. The gateway dials `dns:///worker-headless:50051` with `round_robin`, and the worker closes connections after 30 s so new pods are found. The gateway counts ready workers by DNS every 5 s and multiplies the limit. Prometheus discovers pods with `dns_sd_configs`.
- **Result:** in every dilution run each pod handled exactly 1/N of the texts ([bench/reports/m2-step9-keda.md](../bench/reports/m2-step9-keda.md)). The round-robin test fails with 20 calls and 0 when `round_robin` is removed.
- **Lesson:** "add replicas" only works if the client, the admission math and the monitoring all count replicas too.

### Problem 6: Queue depth was the wrong scaling signal 📉
- **Symptom:** the design said to scale on interactive queue depth with a threshold. With one worker at full load (100 RPS) the average queue depth was only 1.0, peak 3 ([bench/reports/m2-step9-keda.md](../bench/reports/m2-step9-keda.md)).
- **Cause:** admission keeps the queue short on purpose. And queue depth drops as soon as a worker is added, so a low threshold would add a worker, see the queue empty, remove it, and repeat.
- **Fix:** scale on offered load, which doesn't change with the replica count: a new gateway counter `inferedge_offered_texts_total` (admitted and rejected texts), 70 texts/s per worker (70% of the measured 99.9). Jobs scale on Redis Streams lag.
- **Result:** in the demo, 100 RPS gave 2 workers, idle went back to 1 after the 60 s window, and 300 jobs gave 4.
- **Lesson:** a signal that the scaling action itself changes makes a feedback loop that oscillates. Scale on demand, not on symptoms that capacity hides.

### Problem 7: Three small walls on the way to a canary 🧱
- **Symptom:** installing and wiring Argo (step 10) failed three times: `kubectl apply` refused two Argo Rollouts CRDs; the Argo CD Application said its project didn't exist; and `helm upgrade --wait` timed out on the new worker Rollout and marked the release failed.
- **Cause:** (1) client-side apply stores the whole object in an annotation, limited to 256 KiB, and those CRDs are bigger. (2) Argo CD's API server creates the `default` project, and core mode has no API server. (3) Helm 4's readiness check doesn't understand Argo Rollouts' status.
- **Fix:** `kubectl apply --server-side`; a dedicated `AppProject` limited to this repository and namespace (tighter than `default` anyway); Argo CD manages the release, so Helm's wait no longer matters.
- **Lesson:** "lean install" modes leave out pieces other parts quietly expect. Read what core mode drops before relying on it.

- **Found later (M4 Problem 1):** the canary test left the live Argo CD Application tracking the branch `m2-canary`. Once that branch was deleted after M2, production stopped following git until M4 step 1 put it back.

### Problem 8: The same export had different bytes on Linux 🐧
- **Symptom:** the new CI smoke job (step 11) never got an embedding: the worker refused `minilm.onnx` with a checksum mismatch. The weight files matched; only the graph files differed, for both models.
- **Finding it:** GitHub only lets admins read job logs, so the job printed the registry check, the container logs and a per-section fingerprint of the graph as annotations, which anyone can read. The fingerprints narrowed it to two things.
- **Cause:** (1) torch.onnx.export stores debug metadata on every node, such as `pkg.torch.onnx.stack_trace`, with Python source paths that differ by machine. (2) It wrote the attributes of Gemm, LayerNormalization and Shape nodes in a different order on Linux.
- **Fix:** [model/onnx_clean.py](../model/onnx_clean.py) removes node metadata and sorts attributes after every export. Neither changes the graph's meaning: parity is unchanged, and the model version wasn't bumped, so cached embeddings stay valid.
- **Result:** the Linux export matches the registry byte for byte and the smoke job passes ([bench/reports/m2-step11-k6-ci.md](../bench/reports/m2-step11-k6-ci.md)).
- **Lesson:** a checksum is only portable if the file is. The registry's "same bytes" promise held on one machine for two milestones and broke on the first other one.

### Result: gRPC costs nothing measurable, so it's the default 🔌
- **What:** the same image over HTTP and gRPC, alternating, 3 runs each ([bench/reports/m2-step5-grpc.md](../bench/reports/m2-step5-grpc.md)).
- **Result:** every row overlaps (100 RPS with batching: 88.3 against 88.6 successful per second, p95 117 against 118 ms). gRPC is the default for its typed contract and real deadlines; HTTP stays as a fallback.
- **One gap caught in the smoke test:** the worker's `embed` span existed only on the HTTP path; the gRPC servicer now adds it too.

### Result: a second model, and a second "no" to waiting 🔁
- **What:** the cross-encoder reranker through the registry, with its own export and parity gate (max difference from PyTorch 0.0000048, same ranking), served as `POST /v1/rerank` ([bench/reports/m2-step6-reranker.md](../bench/reports/m2-step6-reranker.md)).
- **Batching:** its cost per pair flattens even sooner than MiniLM's (6.75 ms for 1, about 4.6 ms from 5 on), and each request already batches its own passages, so no waiting is right for both models.
- **Load:** with 10 passages per request it sustains about 6.5 requests per second (65 passages per second) at a p95 of about 165 ms; admission rejects the rest at once.

### Problem 4: The LLM benchmark measured a cache 🗃️
- **Symptom:** the first LLM benchmark showed Qwen2.5-0.5B answering in 32 ms to the first token and picked it. Through the gateway, the same model took 0.5 to 3.3 s to the first token.
- **Cause:** llama.cpp caches each slot's prompt. The benchmark sent the same prompt every time, so most requests only processed one new token (37 to 63 ms in llama.cpp's log). A new 52-token prompt took about 1.4 s.
- **Fix:** every benchmark request now starts with a different line, so the cache can't skip the prompt. The re-run flipped the choice to SmolLM2-360M, the fastest at 1, 4 and 8 streams (at 4 streams: 20.0 tokens/s per stream and 40.2 in total against 15.7 and 36.0; first token 850 against 1,089 ms) ([bench/reports/m2-step7-small-llm.md](../bench/reports/m2-step7-small-llm.md)).
- **Lesson:** a benchmark that repeats one input measures the system's caches, not the system. The embedding benchmark already used unique texts for this reason; the LLM one has to as well.

### Result: generation streams, with its own limit 💬
- **What:** `POST /v1/generate` proxies llama.cpp's streaming endpoint as server-sent events, with a separate admission gate of 4 streams and the request deadline bounding the stream.
- **Result:** through the gateway, one request streams at 30 to 36 tokens/s; four at once get about 20 tokens/s each; a fifth is rejected immediately.

### Result: Kubernetes again, in less memory ☸️
- **What:** a Helm chart (`charts/inferedge`) on a one-node k3d cluster with Traefik as the ingress (ADR-0012).
- **Result:** the whole M2 stack (gateway, worker with two models, Redis, Prometheus, Jaeger, llama.cpp) ran in a 1.51 GiB k3d node, against about 3.8 GB for Docker Desktop's Kubernetes with only the v1 stack. Through Traefik both a 1.1 MB and a 3 MB body got the gateway's JSON 400, which closes the gap left in M1 Problem 1.
- **Two snags:** kubectl couldn't reach the new cluster at `host.docker.internal` (fixed with `--api-port 127.0.0.1:6550`), and free host memory still fell to about 100 MB with everything deployed, so the LLM and Jaeger can be switched off in the chart.

### Result: more workers spread the load and shrink batches ⚖️
- **What:** batch dilution at 1, 2 and 4 workers on k3d, 3 runs each ([bench/reports/m2-step9-keda.md](../bench/reports/m2-step9-keda.md)).
- **Numbers (median):** at 100 RPS the average batch went from 2.74 texts (1 worker) to 1.18 (2) and about 1.0 (4); rejections went from 3.6% to 0% with 2 workers.
- **Limit:** four workers don't fit on this 7.9 GB laptop: two of the three runs paged heavily, and the 4-worker 100 RPS row (up to 29.6% errors) reflects that, not the platform.

### Result: a bad worker version rolls itself back 🔙
- **What:** a worker canary through git, Argo CD and Argo Rollouts, checked on the canary pods only ([bench/reports/m2-step10-canary.md](../bench/reports/m2-step10-canary.md)).
- **Numbers:** a harmless change was promoted after both pauses (canary p95 queue wait 18 to 24 ms, no drops). The running-example incident, `MAX_WAIT_MS=500`, was rolled back 61 s after the canary started: p95 queue wait 476 ms against a 100 ms limit, 23.6% of its requests dropped against 5%.
- **Detail that mattered:** a canary that gets no calls would pass on "no data", so a traffic check comes first, after a 60 s delay for the gateway to find the new pod.

### Result: the M2 gate 🏁
- **What:** M1's final images (rebuilt from `775a4f0`, run with M1's settings) against M2's, alternating on Compose, 3 runs each ([bench/reports/m2-gate.md](../bench/reports/m2-gate.md)).
- **Numbers (median):** at 50 RPS with batching, 25.0 → 50.0 successful requests per second, errors 49.6% → 0%, p95 277 → 49 ms. At 100 RPS with batching, 30.6 → 84.8 per second, errors 69.2% → 15.0%. At 10 RPS the p95 fell from 100 to 39 ms (no batching) and 126 to 59 ms (batching).
- **Step 9 on its own** (step 8 against M2 final): every row overlaps, so counting workers costs nothing with one worker.
- **The design's gate** ("adaptive matches or beats the best fixed setting") was not met as written; ADR-0011 ships the best fixed setting instead (Level 4).

## 🗂️ Every file this milestone added or changed

| File | What it does |
|---|---|
| [worker/model.py](../worker/model.py) | `ORT_INTRA_OP_THREADS`; `RerankModel` |
| [worker/batch_policy.py](../worker/batch_policy.py), [models/batch_table.yaml](../models/batch_table.yaml), [bench/batch_table.py](../bench/batch_table.py) | Batch cost table and the adaptive policy (an option since ADR-0011) |
| [worker/batcher.py](../worker/batcher.py), [worker/main.py](../worker/main.py) | Policy choice, encode cap, gRPC server start, reranker |
| [proto/inferedge/v1/worker.proto](../proto/inferedge/v1/worker.proto), [worker/grpc_server.py](../worker/grpc_server.py), [gateway/grpcclient.go](../gateway/grpcclient.go) | gRPC contract, server (connection age), client (`round_robin`) |
| [gateway/rerank.go](../gateway/rerank.go), [gateway/generate.go](../gateway/generate.go) | `/v1/rerank`, `/v1/generate` (SSE) |
| [gateway/admission.go](../gateway/admission.go), [gateway/workers.go](../gateway/workers.go) | 100 ms budget, generate gate, offered-load counter, limit x ready workers |
| [model/export_reranker.py](../model/export_reranker.py), [model/verify_reranker_parity.py](../model/verify_reranker_parity.py), [model/fetch_llm.py](../model/fetch_llm.py), [model/onnx_clean.py](../model/onnx_clean.py) | Reranker export and parity, LLM download, identical exports on every machine |
| [models/registry.yaml](../models/registry.yaml), [models/llm_candidates.yaml](../models/llm_candidates.yaml) | Three models with checksums; LLM candidates |
| [charts/inferedge/](../charts/inferedge/) | Helm chart: headless Service, Prometheus pod discovery, KEDA, Rollout and analysis, laptop profile |
| [deploy/argo/](../deploy/argo/) | Argo CD project and Application |
| [bench/sweep.py](../bench/sweep.py), [bench/llm_bench.py](../bench/llm_bench.py), [bench/dilution.py](../bench/dilution.py), [bench/scale_demo.py](../bench/scale_demo.py), [bench/canary_demo.py](../bench/canary_demo.py), [bench/k6/smoke.js](../bench/k6/smoke.js) | Capacity, LLM, dilution, KEDA and canary demos, k6 smoke test |
| [.github/workflows/ci.yml](../.github/workflows/ci.yml) | `smoke` job |
| [docs/adr/0011-work-conserving-batching.md](../docs/adr/0011-work-conserving-batching.md), [docs/adr/0012-k3d-and-helm.md](../docs/adr/0012-k3d-and-helm.md) | Decisions |
| [bench/reports/](../bench/reports/) | One report per step, [m2-gate.md](../bench/reports/m2-gate.md) |

## 🎯 Interview questions and answers

**Q:** What was the biggest improvement in M2, and how did you find it?
**A:** A thread count. I was building a table of inference time per batch size and the numbers made no sense: a batch of 4 was faster than a batch of 3, and one text had a 70 ms p90. The worker container is limited to 1.5 CPUs but ONNX Runtime saw 8 cores and started 8 threads, so the kernel throttled the container every period. One setting fixed it, and one worker's capacity went from about 20 to 99.9 requests per second. At 50 RPS the gate went from half the requests failing to none.

**Q:** Your design promised adaptive batching. What happened?
**A:** I measured the best fixed setting first, and it was "don't wait". Under load a worker already batches whatever queued while it was busy, and after the thread fix a bigger batch barely lowers the cost per text, so waiting only idles the worker. The adaptive rule lost to it. I recorded that in an ADR, made "no wait" the default, kept adaptive as an option for heavier models, and dropped the planned feedback controller.

**Q:** How does autoscaling work, and what did it take?
**A:** KEDA scales the workers from 1 to 4 on offered texts per second and on the job backlog. Before that could help, three parts had to know about more than one worker: gRPC keeps one connection, so the gateway needed `round_robin` over a headless Service and the worker a maximum connection age; the admission limit had to grow with the number of ready workers; and Prometheus had to scrape every pod. I first planned to scale on queue depth, but admission keeps the queue near 1 and it empties when a worker is added, so it would have flapped.

**Q:** How do you stop a bad configuration reaching production?
**A:** Two gates. CI runs a k6 smoke test on every push, and the running-example mistake, `MAX_WAIT_MS=500`, breaks all three of its thresholds. In the cluster, a worker change goes through git, Argo CD and an Argo Rollouts canary whose analysis looks only at the canary pods; the same mistake was rolled back 61 seconds after the canary started. The analysis also requires traffic, because a canary that gets no calls would otherwise pass on empty data.

**Q:** What would you do differently?
**A:** I'd check what a container sees before trusting any benchmark: the thread problem sat under every M0 and M1 number. And I'd plan for the laptop's limits earlier: Kubernetes, four workers and Argo together left a few hundred MB free, so several demos ran while the machine was paging, and I had to label those numbers as demos rather than benchmarks.

## 📝 Q&A log (added when you ask about this milestone)

*(empty)*
