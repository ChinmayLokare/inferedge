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
