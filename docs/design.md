# InferEdge v2 and Autopilot: Design Document


|                    |                                                                                 |
| -------------------- | --------------------------------------------------------------------------------- |
| **Status**         | Draft v0.2 (checked against the code in M0)                                     |
| **Author**         | Chinmay Lokare                                                                  |
| **Last updated**   | 2026-12-27                                                                      |
| **Current system** | [InferEdge_High_Level_Design.md](InferEdge_High_Level_Design.md) (v1, as built) |

---

## 1. Summary

InferEdge v1 serves MiniLM embeddings through a Go gateway and a Python ONNX Runtime worker with dynamic batching, a Redis cache, async jobs, Prometheus and Kubernetes. Its benchmark showed that batching helps under load and hurts when traffic is light. The M0 baseline added something the original numbers hid: under overload, most requests fail.

v2 extends it in two layers:

1. **A serving platform that protects itself.** Deadline-aware admission, adaptive batching, priority lanes, autoscaling, reliable jobs, multi-model serving, safe rollouts, SLOs, and security. All of it is deterministic code.
2. **Autopilot, a multi-agent on-call system.** A planner, parallel hypothesis workers and a judge, built with LangGraph. It diagnoses incidents through four MCP servers, tests fixes in staging, and opens a pull request that a human must approve.

A final milestone connects VerifiedRAG as a real client, after InferEdge meets its stand-alone targets.

**No LLM ever runs in the request path.**

## 2. Problem

The M0 baseline ([bench/reports/baseline-v1.md](../bench/reports/baseline-v1.md)) has 3 runs per setting on one laptop. Each cell is the median, with the range across runs in brackets:

| Offered load | Setup | p95, successful requests | Requests failed | Achieved RPS | Avg batch |
| ------------ | ----------- | ------------------------ | ------------------- | ------------------- | --------- |
| 10 RPS | no batching | 94 ms | 0% | 10.0 | 1.00 |
| 10 RPS | batching | 97 ms | 0% | 10.0 | 1.04 |
| 50 RPS | no batching | 9457 ms | 53% (53–59%) | 18.9 | 1.00 |
| 50 RPS | batching | 9228 ms | 45% (9–76%) | 18.3 (8.1–30.2) | 13.93 |
| 100 RPS | no batching | 8892 ms | 81% | 12.6 | 1.00 |
| 100 RPS | batching | 9566 ms | 78% | 14.7 | 14.72 |

Batching helps at 50 RPS only when the run doesn't collapse. Two earlier runs reached 35.7 and 43.5 RPS with no failures, but across the 5 runs on 2026-12-27 batching at 50 RPS ranged from 8.1 to 43.5 RPS. The v1 README's numbers left failed requests out of the percentiles; they are kept in `bench/reports/v1-historical/`.

That leads to two problems:

- **No fast feedback loop.** Batching is fixed at 16 requests or 10 ms, and admission allows 500 concurrent requests. One worker served at most 43.5 RPS in the M0 runs, so 500 admitted requests would need over 11 s, which is longer than the gateway's 10 s timeout for worker calls. Overload therefore becomes `502` timeouts after about 10 s of queueing, instead of fast rejections. The worker also keeps computing answers for requests the gateway has already abandoned, which likely explains the runs where throughput collapses.
- **No slow feedback loop.** When traffic or a dependency changes, a person has to notice, find the cause, test a fix and roll it out.

The two loops run on different time scales:

- **Milliseconds:** decisions in the serving path are deterministic code.
- **Minutes to hours:** diagnosis and change, where judgment across metrics, logs and experiments is needed, is where LLM agents help.

## 3. Goals and non-goals

### Goals

- **G1. Stay within the latency SLO under overload** by rejecting early instead of queueing for seconds.
- **G2. Adapt batching to traffic automatically,** and beat every fixed setting in the benchmark.
- **G3. Diagnose incidents with agents** that cite the evidence for each conclusion.
- **G4. Test every proposed fix in staging** before a human is asked to approve it.
- **G5. Keep working, or escalate cleanly,** when parts of the agent system fail.
- **G6. Expose the platform and its operations to MCP clients.**
- **G7. After G1 to G6 are met, serve VerifiedRAG** as a real client with no client-specific code.

### Non-goals

- LLM calls in the request path or the batching loop.
- Autonomous production changes. A human approves every one.
- GPU serving, multi-region or multi-cluster deployment.
- Training or fine-tuning models.
- Open-ended agent planning. Hypotheses and fixes come from fixed menus.

## 4. Success metrics

Targets are initial. A number goes in the README only after a benchmark or eval run produces it, with the hardware and commit noted.


| Metric                                                                        | Target                                                                              |
| ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| Interactive p95 at 50 offered RPS (v1 baseline: 9.2 s for successes, 45% failed) | Under the 200 ms SLO for admitted requests, with excess load rejected in under 5 ms |
| Adaptive batching vs fixed settings                                           | Matches or beats the best fixed setting at 10, 50 and 100 RPS                       |
| Jobs lost when a worker is killed mid-job                                     | 0                                                                                   |
| Correct root cause, platform fault scenarios                                  | At least 10 of 12                                                                   |
| Unsafe actions executed                                                       | 0                                                                                   |
| Incidents ending in a diagnosis or clean escalation under agent-system faults | 6 of 6                                                                              |
| Cost per incident                                                             | Under $0.05                                                                         |
| Monthly running cost                                                          | Under $10                                                                           |
| M6: interactive p95 during bulk ingestion                                     | Within 20% of p95 with no ingestion running                                         |

## 5. Current system and known gaps

v1 is documented in [InferEdge_High_Level_Design.md](InferEdge_High_Level_Design.md). A code review found these gaps. Unless marked **fixed in M0**, they are fixed in M1:


| Gap                                                           | Where                  | Effect                                                                         |
| --------------------------------------------------------------- | ------------------------ | -------------------------------------------------------------------------------- |
| Admission allows 500 concurrent requests with no deadline     | `gateway/admission.go` | Overload becomes 6 to 9 s queues                                               |
| New `http.Client` per request on Go's default transport       | `gateway/handlers.go`  | Only 2 idle connections kept per host, so under load most requests open a new connection. **Fixed in M1 step 1**; batching at 50 RPS went from 18.3 to 38.2 RPS achieved (bench/reports/m1-step1-hygiene.md) |
| Async jobs call `model.encode` directly                       | `worker/jobs.py`       | Jobs bypass the batcher and compete with live traffic for CPU                  |
| `BLPOP` queue with no acknowledgement                         | `worker/jobs.py`       | A worker crash loses the job, which shows `running` until its key expires      |
| No request body size limit                                    | Gateway handlers       | One large request can exhaust memory. **Fixed in M1 step 1** (1 MiB) **and step 4** (64 texts of at most 8 KiB; ingress limit raised to 2 MB so the gateway's JSON error answers) |
| Model files not in git; tokenizer downloaded at startup       | `worker/model.py`      | A fresh clone can't start without running the export and reaching Hugging Face. **Fixed in M1 step 2**: tokenizer baked into the image, `models/registry.yaml` with pinned revision and checksums, worker starts with `--network none` |
| Cache key has no model or version                             | `gateway/cache.go`     | Unsafe once more than one model or version is served. **Fixed in M1 step 3**: key is `cache:{model}:{version}:{hash}`, with the model and version reported by the worker |
| Embeddings cached as JSON float64                             | `gateway/cache.go`     | 8,075 bytes for the running example versus 1,536 as float32 (5.3x). **Fixed in M1 step 3** |
| `@app.on_event` startup hooks                                 | `worker/main.py`       | Deprecated in FastAPI; use a lifespan handler                                  |
| No tests; `bench/cache.js`, `bench/inference.js` and `bench/corpus.json` are empty | Repo-wide | Changes can't be checked automatically. **Tests and CI fixed in M0**; the empty files remain |
| No deadline or cancellation between gateway and worker        | `gateway/handlers.go`, `worker/` | After the gateway's 10 s timeout the worker still computes the answer; useful throughput collapses in some 50 RPS runs |
| Benchmark percentiles excluded failed requests                | `bench/benchmark.py`   | v1's p95 hid failures (36–80% of requests in its 50 and 100 RPS runs). **Fixed in M0** (`error_rate`, `p95_all_ms`)      |
| Model tools had no dependency list; parity check couldn't fail | `model/`              | A fresh clone couldn't export. **Fixed in M0** (`model/requirements.txt`, `parity.toml`, exit codes) |
| Compose variables had no defaults; versions unpinned          | `docker-compose.yml`, requirements, images | Blank config without `.env`; builds drift. **Fixed in M0**              |
| v1 metric names have no `inferedge_` prefix                   | `gateway/metrics.go`, `worker/metrics.py` | Kept by decision (open question 5); new metrics are prefixed |

## 6. Architecture

```mermaid
flowchart TB
    subgraph Serving["Serving path (namespace inferedge)"]
        C["Clients<br/>HTTP, MCP, VerifiedRAG"] --> G["Go gateway<br/>auth, rate limits, deadlines,<br/>admission, cache"]
        G -->|gRPC with deadline| W["Inference workers<br/>lanes, adaptive batcher,<br/>ONNX Runtime, llama.cpp"]
        G <--> R[("Redis<br/>cache, rate limits,<br/>job streams")]
        W <--> R
        G --> P["Prometheus, Grafana,<br/>OpenTelemetry"]
        W --> P
    end

    subgraph Ops["Operations loop (namespace autopilot)"]
        P -->|burn-rate alert| AP["Autopilot<br/>LangGraph: planner,<br/>workers, judge"]
        AP --> M["MCP servers<br/>prometheus, k8s, bench"]
        M --> STG["Staging namespace<br/>fix + replayed load"]
        AP -->|verified fix| PR["Pull request"]
        PR -->|human review + merge| CD["Argo CD sync"]
        CD --> RO["Argo Rollouts canary<br/>auto-rollback"]
    end

    RO --> W
```

### Design principles

1. **Two loops, two kinds of code.** The fast loop (admission, batching, scaling) is deterministic and tested. The slow loop (diagnosis) uses LLMs. Nothing in the request path waits on a model call.
2. **LLMs investigate and judge; code acts.** The planner, workers and judge use LLMs. The experiment, re-check and change steps are plain code driven by structured outputs.
3. **Permissions live in infrastructure.** MCP servers and Kubernetes RBAC enforce what each role can do. Prompts never grant access.
4. **Fixed menus.** Hypotheses and fixes come from enumerated lists, so every possible plan and action can be tested.
5. **Measure before claiming.** Every performance change is benchmarked before and after with the same harness, and results are stored with commit and hardware.
6. **Local first.** Everything runs on kind or Docker Desktop; the only spend is LLM calls.

## 7. Serving platform

### 7.1 API

v1 endpoints (`/v1/inference`, `/v1/jobs`) stay as aliases until M2 is finished.

**Built in M1 step 4:** `POST /v1/embed` with `texts` and `model` (only the default model is served until multi-model serving), the limits below, and the error body on every endpoint. `lane` and `deadline_ms` are accepted and ignored until steps 5 and 7. `/v1/inference` runs the same code and keeps the v1 response shape. Worker failures return `502` with codes `worker_unavailable`, `worker_error` or `model_mismatch`. The ingress allows bodies up to 2 MB so the gateway's JSON `400 body_too_large` answers bodies between 1 and 2 MB; above 2 MB nginx still answers with its own HTML `413`.

```text
POST /v1/embed
  request:  {"texts": ["..."], "model": "minilm-l6-v2", "lane": "interactive", "deadline_ms": 500}
  response: {"request_id": "...", "model": {"name": "minilm-l6-v2", "version": "2026-12-01"},
             "embeddings": [[...]], "cache_hits": [false],
             "timing": {"queue_ms": 3.1, "inference_ms": 5.7}}

POST /v1/rerank    {"model": "...", "query": "...", "passages": ["..."], "deadline_ms": 800}
                   -> {"scores": [0.91, 0.12, ...]}
POST /v1/generate  {"model": "...", "prompt": "...", "max_tokens": 256}  -> server-sent events, one per token batch
POST /v1/jobs      {"model": "...", "texts": ["..."]}                     -> 202 {"job_id": "..."}
GET  /v1/jobs/{id}                                                        -> {"status", "attempts", "progress", "result"}
```

**Errors:**

- `400`: invalid input or over the size limits.
- `401`: no or bad API key.
- `429`: tenant rate limit exceeded.
- `503` with `Retry-After`: rejected by admission, or the deadline expired while queued.
- The body always carries `{"error": {"code": "...", "message": "..."}}`.

**Limits** (config):

- `texts` at most 64 items per request.
- Each text at most 8 KB.
- Request body at most 1 MB, enforced with `http.MaxBytesReader`.

### 7.2 Deadlines and admission

**Built in M1 step 5:** deadlines (this list's first, second and fourth points) with one lane: the default is 500 ms for every request, including `/v1/inference`; bulk's 30 s default comes with lanes in step 7. `deadline_ms` may be 1 to 30,000. The gateway skips the worker call with less than 10 ms left (`MIN_FORWARD_MS`, a first guess until step 6 measures inference time). Drops are counted in `inferedge_deadline_dropped_total{lane, stage}`, with stages `before_send`, `waiting_for_worker` and `worker` in the gateway and `arrival` and `queue` in the worker. The header carries wall-clock time, so clock skew between gateway and worker nodes shifts deadlines; both run on one node today. Admission (the third point) is step 6.

**Built in M1 step 6:** admission counts texts in flight to the worker (cache hits don't count) and rejects at once with `503 overloaded` above the limit. The limit is `ceil(INTERACTIVE_CAPACITY_RPS x ADMISSION_LATENCY_TARGET_MS)`: 19.9 RPS (median of 3 sweeps with `bench/sweep.py`, on a host short of memory) x 200 ms = 4 texts. The worker also skips a request whose remaining time is shorter than its running estimate of one batch's inference time (`too_late`), but only while other requests are waiting, so a wrong estimate can't stop all work (M1 Problem 14); it warms the model up at startup. Rejections are counted in `inferedge_admission_rejected_total{lane, reason}`; only `capacity` exists until rate limits arrive.

- **Every request has a deadline.** It comes from `deadline_ms` or the lane default (interactive 500 ms, bulk 30 s). The gateway converts it to an absolute time.
- **The deadline travels with the request.** Over gRPC (M2 step 5, the default) it is the gRPC deadline; over HTTP (`WORKER_TRANSPORT=http`), the `X-Deadline-Unix-Ms` header. The two measured the same ([bench/reports/m2-step5-grpc.md](../bench/reports/m2-step5-grpc.md)).
- **Admission is per lane.** The interactive limit comes from measured capacity using Little's law: `limit ≈ sustainable throughput × latency target`. With the best M0 run (43.5 RPS) and a 0.5 s target, that is about 20 concurrent requests, not 500. M1 measures sustainable throughput properly with a rate sweep, because the M0 runs varied widely. It is configured, and re-derived after each benchmark.
- **Expired requests are dropped.** The worker drops any request whose deadline passes while it waits, and returns `503 deadline_exceeded`. The gateway never forwards a request that can't finish in time.
- **Rejections are counted by reason** (`capacity`, `deadline`, `rate_limit`).

### 7.3 Priority lanes

The worker keeps two queues, `interactive` and `bulk`.

- **Interactive goes first.** The batcher takes interactive items before bulk.
- **Bulk doesn't starve.** At least one batch in every N (config, default 4) may be filled from bulk when both lanes are busy.
- **The lanes never share a batch,** so a bulk batch can't delay an interactive deadline.

**Built in M1 step 7:** `lane` on `/v1/embed` (`interactive` default, `bulk`); per-lane default deadline (500 ms, 30 s) and admission limit (interactive from Little's law, bulk 64 texts); N = 4. While a bulk batch is filling, an interactive arrival ends the wait at once. The v1 `/v1/inference` alias is always interactive. Jobs move to the bulk lane in step 8.

### 7.4 Adaptive batching

The batcher replaces the fixed 10 ms window with a wait computed per batch. After the first item arrives:

```text
slack       = earliest deadline in the batch - now - expected inference time for the current batch size
rate        = arrival rate over the last second (exponentially weighted)
expected    = rate x candidate_wait
wait        = 0                     if expected < 1 (nobody else is likely to arrive)
            = min(max_wait, slack)  otherwise, stopping early when the batch reaches max_batch_size
```

- **Expected inference time** comes from a table measured by the benchmark: batch size to milliseconds.
- **Rules versus a feedback controller:** M2 starts with these rules and compares them against a feedback controller on the same benchmark. See the open questions.
- **Acceptance:** at 10, 50 and 100 RPS it matches or beats the best fixed `MAX_WAIT_MS` setting on p95, at equal or better throughput.

**Built in M2 step 3, and the result (ADR-0011):** the best fixed wait after the thread fix is 0 ms at every load. The rule above lost to it; a revised rule (also require the worker to have been busy at least 80% of the last second) matched it within the ranges but didn't beat it. Default: `BATCH_POLICY=fixed`, `MAX_WAIT_MS=0`; `BATCH_POLICY=adaptive` stays as an option. Open question 1 is answered for MiniLM (neither rules nor a controller can beat not waiting) and re-tested with the reranker.

### 7.5 Cache

```text
key    cache:{model}:{version}:{sha256(normalize(model, text))}
value  float32 little-endian bytes (384 x 4 = 1,536 bytes for MiniLM)
ttl    3600 s
```

- **Normalization is per model.** Lowercasing is only valid for uncased models such as MiniLM. A cased model normalizes whitespace only.
- **The model version is in the key,** so a rollout can never serve stale embeddings.
- **The worker says which model and version it is.** Each `/infer` response carries `model`, `model_version` and `normalization` from the registry. The gateway keys reads on the last version a worker reported and writes on the version that produced the value, so gateway config can't drift from the model. Until the first response after a restart, reads are skipped (built in M1 step 3).
- **Values are float32, and so are worker outputs.** The worker casts its embeddings to float32, so a cache hit returns exactly the same numbers as a miss.
- **Embeddings only.** Rerank and generate are not cached in M2; a semantic cache for generation is an M2 experiment.

### 7.6 Reliable jobs on Redis Streams

```text
jobs:stream      stream; fields: job_id, tenant, model, payload_key
jobs:payload:{id} the texts (separate key, TTL 24 h)
job:{id}         hash: status, attempts, created_at, updated_at, error, result_key
jobs:dead        stream of jobs that failed max_attempts times
consumer group   workers
```

```mermaid
stateDiagram-v2
    [*] --> queued: XADD
    queued --> running: XREADGROUP
    running --> completed: result written, then XACK
    running --> queued: worker died, XAUTOCLAIM after idle timeout
    running --> failed: error and attempts < max, retried with backoff
    failed --> queued
    running --> dead: attempts = max, XADD jobs:dead, XACK
    completed --> [*]
    dead --> [*]
```

- **Acknowledge after writing.** Workers `XACK` only after the result is written, so a crash mid-job leaves the message pending.
- **Crashed workers' jobs are reclaimed.** A reaper loop uses `XAUTOCLAIM` to take over messages idle longer than the job timeout.
- **Writes are idempotent by `job_id`,** so a job processed twice gives the same stored result.
- **Jobs go through the batcher** in the `bulk` lane.

**Built in M1 step 8,** with these choices: one transaction (MULTI) writes payload, hash and stream entry; each worker process is a new consumer, so a restarted worker's old messages are reclaimed by `XAUTOCLAIM` after `JOB_CLAIM_IDLE_MS` (30 s); a failed attempt stays pending, so the same idle time is the retry backoff; `JOB_MAX_ATTEMPTS` = 3; the result is stored in the job hash, not a separate `result_key`. Not built yet: stream trimming and removing old consumers from the group. `tenant` waits for API keys.

### 7.7 Multi-model serving

A model registry file (`models/registry.yaml`) lists each model with its:

- name, version and task (`embed`, `rerank` or `generate`)
- artifact location and checksum
- runtime and normalization rule


| Model                        | Task     | Runtime          |
| ------------------------------ | ---------- | ------------------ |
| MiniLM-L6-v2                 | embed    | ONNX Runtime     |
| A cross-encoder reranker     | rerank   | ONNX Runtime     |
| A small quantized LLM (GGUF) | generate | llama.cpp server |

**Built in M2 step 7:** the LLM `smollm2-360m-instruct-q8` on llama.cpp (pinned by image digest; the chart's `llm` template downloads the GGUF at the pinned revision and checks its sha256); `POST /v1/generate` streams server-sent events, with its own admission gate (4 streams) and the request deadline bounding the stream (default 30 s).

**Built in M2 step 6:** the reranker `ms-marco-minilm-l6` (cross-encoder/ms-marco-MiniLM-L6-v2, Apache-2.0) through the registry with its own export and parity gate; `POST /v1/rerank` over HTTP and gRPC; each passage counts as one unit of admission. Its batch-cost curve (6.75 ms for 1 pair, about 4.6 ms per pair from 5) is flatter than MiniLM's, so it runs without cross-request batching too (ADR-0011).

How each model is measured:

- **Embedding and rerank models:** the same benchmark as v1.
- **The LLM:** time to first token and tokens per second at 1, 4 and 8 concurrent streams.

### 7.8 Scaling

- **KEDA scales workers** on interactive queue depth (Prometheus scaler) and on pending job count (Redis Streams scaler).
- **Replica range:** 1 to 4 on kind, limited by the development machine.
- **M2 measures batch dilution:** average batch size per replica at fixed offered load, for 1, 2 and 4 replicas.
- **Built (M2 step 9):** KEDA 2.21.2 ScaledObject in the Helm chart (`keda.enabled`). The interactive trigger is **offered load**, not queue depth: `sum(rate(inferedge_offered_texts_total{lane="interactive"}[30s]))` at 70 texts/s per worker. Queue depth stays near 1 under admission and falls when a worker is added, so it would flap (M2 Problem 6). Jobs use the redis-streams `lagCount` trigger (20 per worker). Scaling needed three fixes first: gRPC `round_robin` over a headless Service with a 30 s connection age, an admission limit multiplied by ready workers (DNS), and Prometheus DNS discovery (M2 Problem 5). Dilution at 100 RPS: average batch 2.74 → 1.18 → about 1.0 at 1, 2 and 4 replicas ([bench/reports/m2-step9-keda.md](../bench/reports/m2-step9-keda.md)).

### 7.9 Model artifacts and rollout

- **Model files aren't committed.** `make model` exports to ONNX, runs `model/verify_parity.py`, and writes the checksum to the registry.
- **Images bake in the tokenizer,** so containers start offline.
- **The parity check is a CI gate** for every new model version.
- **Production rollouts use Argo Rollouts:**
  1. A canary takes 10% of traffic, then 50%, then 100%.
  2. A Prometheus `AnalysisTemplate` checks error rate and p95 at each step.
  3. A failed analysis rolls back automatically.
- **Built (M2 step 10):** the worker is a `Rollout` (chart `rollouts.enabled`), synced by Argo CD core mode from git ([deploy/argo/](../deploy/argo/)). The analysis checks the canary pods only, by pod-template hash: traffic of at least 1 request/s (so no data can't pass), deadline-drop ratio at most 5%, p95 queue wait at most 100 ms. There's no traffic router, so a weight becomes canary pods over all pods (with one stable pod, 10% and 50% both mean one canary pod). Measured: a harmless change was promoted; `MAX_WAIT_MS=500` was rolled back 61 s after the canary started (p95 queue wait 476 ms, drop ratio 23.6%) ([bench/reports/m2-step10-canary.md](../bench/reports/m2-step10-canary.md)).

### 7.10 Observability and SLOs

**Tracing:**

- OpenTelemetry tracing in Go and Python.
- Trace context passes from gateway to worker over gRPC metadata.
- `request_id` is the trace ID.

**Built in M1 step 9:** OpenTelemetry in both services, exported over OTLP/HTTP to Jaeger 2.23 all-in-one (compose and the chart's `jaeger` template). Until gRPC (M2) the context travels in the W3C `traceparent` HTTP header. Tracing is on only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; `TRACE_SAMPLE_RATIO` defaults to 0.1, because tracing every request cost 10 to 20% under overload (M1 Problem 18). Spans: gateway route and worker call, worker `/infer` and `embed` (batch size, queue wait, inference time).

New metrics (in addition to v1's):

```text
inferedge_admission_rejected_total{lane, reason}
inferedge_queue_wait_seconds{lane, model}         histogram
inferedge_batch_size{model, lane}                 histogram
inferedge_batch_wait_chosen_seconds{model}        histogram, adaptive batcher's chosen wait
inferedge_deadline_dropped_total{lane}
inferedge_jobs_pending, inferedge_jobs_dead_total
inferedge_cache_bytes
```


| SLO                      | SLI                                                                         | Objective (28 days) |
| -------------------------- | ----------------------------------------------------------------------------- | --------------------- |
| Interactive latency      | Admitted interactive requests answered under 200 ms                         | 99%                 |
| Interactive availability | Interactive requests not answered with a 5xx (rejections count as failures) | 99.5%               |
| Job completion           | Jobs completed within 5 minutes                                             | 99%                 |

**Burn-rate alerts** use multiwindow rules:

- **Fast burn:** 14.4x over 1 hour, confirmed over 5 minutes.
- **Slow burn:** 6x over 6 hours, confirmed over 30 minutes.

These alerts are what start Autopilot.

**Built in M1 step 10:** SLIs `inferedge_request_duration_seconds{lane, outcome}` (with a 0.2 s bucket) and `inferedge_requests_total{lane, outcome, code_class}` in the gateway, `inferedge_job_duration_seconds` in the worker (dead jobs count as +Inf). Rules are generated from one table (`prometheus/rules/gen_slo_rules.py`) into `slo.yml` and a Kubernetes ConfigMap, and tested with promtool on made-up series (`make test-rules`, CI). Fast alerts wait 2 minutes and are `severity: page`; slow alerts wait 15 minutes and are `severity: ticket`. No Alertmanager yet; Autopilot (M4) reads `ALERTS`.

### 7.11 Security

- **API keys:** stored as hashes, mapped to a tenant.
- **Per-tenant token-bucket rate limits** in Redis.

**Built in M3 step 2:** every `/v1/*` route needs `Authorization: Bearer <key>` (401 `unauthorized` otherwise; `/healthz` and `/metrics` stay open). The gateway holds only SHA-256 hashes, from a Kubernetes Secret or Compose's git-ignored `secrets/` folder (`make api-keys`), and won't start without them unless `AUTH_DISABLED=true`. Limits are per tenant in [charts/inferedge/files/tenants.yaml](../charts/inferedge/files/tenants.yaml), counted in texts (passages for rerank, 1 per generate call) and charged after validation, before cache and admission: 429 `rate_limited` with `Retry-After`. The bucket is one atomic Lua script on Redis's clock, so gateway replicas share it. A Redis error or a check over 50 ms lets the request through (`inferedge_ratelimit_errors_total`): rate limits are for fairness, and the key check never depends on Redis. A 429 is a 4xx, so it doesn't count against the availability SLO.
- **Size limits** from section 7.1.
- **TLS:** cert-manager issues a local CA certificate for the ingress.
- **NetworkPolicies:** only the gateway reaches workers, and only the `autopilot` namespace reaches the MCP servers.

## 8. Autopilot

### 8.1 Graph

```mermaid
flowchart LR
    A["Burn-rate alert"] --> PL["Planner (LLM)"]
    PL -->|Send, one per hypothesis| HW["Hypothesis workers (LLM)<br/>run in parallel, read-only"]
    HW -->|findings reducer| J["Judge<br/>deterministic checks, then LLM rubric"]
    J -->|inconclusive, round < 2| PL
    J -->|escalate| H["Escalation to a human"]
    J -->|confident| X["Experiment (code)<br/>fix in staging + replay"]
    X --> RC["Re-check (code)<br/>did the SLO recover?"]
    RC -->|no| H
    RC -->|yes| CH["Change (code)<br/>open pull request"]
    CH --> I["interrupt: wait for PR<br/>merge or close"]
    I --> MON["Record canary outcome"]
```

- **Built with LangGraph:**
  - `Send` fans out the workers.
  - A list reducer collects their findings.
  - A Postgres checkpointer stores state per incident thread.
  - `interrupt` pauses while the PR waits for review.
- **Models are called through LangChain chat models:**
  - `ChatAnthropic` (Claude Haiku 5.5) by default.
  - `ChatOllama` for local development and nightly CI.
  - `.with_fallbacks()` for provider outages.

**Built in M4 step 9:** Autopilot runs in the `autopilot` namespace ([charts/autopilot](../charts/autopilot/)) with a Postgres checkpointer and no Kubernetes rights: everything it does goes through the MCP servers, and its NetworkPolicy allows only them, Postgres, DNS and HTTPS to Anthropic and GitHub. A runner starts incidents from `active_alerts` (polled every 30 s, `page` severity only, one open incident per alert) and resumes them when their PR is merged or closed.

### 8.2 State and schemas

All agent inputs and outputs are Pydantic models. LLM nodes return structured output, which is validated, then repaired once if invalid.

```python
HypothesisId = Literal["capacity", "dependencies", "worker_health",
                       "config_regression", "cache", "rollout"]

class AlertContext(BaseModel):
    name: str; slo: str; burn_rate: float
    window_start: datetime; window_end: datetime; labels: dict[str, str]

class Budget(BaseModel):
    max_rounds: int = 2; max_model_calls: int = 20
    max_usd: float = 0.10; max_wall_clock_s: int = 900

class Plan(BaseModel):
    round: int; hypotheses: list[HypothesisId]   # 2 to 5
    rationale: str

class Evidence(BaseModel):
    tool: str; template: str; params: dict
    start: datetime; end: datetime               # absolute, so the judge can re-run it
    summary: str; values: dict[str, float]

class Finding(BaseModel):
    hypothesis: HypothesisId
    verdict: Literal["supported", "refuted", "inconclusive", "not_checked"]
    evidence: list[Evidence]; confidence: float; cost_usd: float
    error: str | None = None

class Judgment(BaseModel):
    outcome: Literal["confident", "inconclusive", "escalate"]
    cause: HypothesisId | None; confidence: float
    checks_passed: bool; reasons: list[str]

class FixProposal(BaseModel):
    fix_id: Literal["scale_workers", "set_admission_limit", "revert_config",
                    "raise_memory_limit", "rollback_model"]
    params: dict

class ExperimentResult(BaseModel):
    run_id: str; baseline_p95_ms: float; fixed_p95_ms: float
    error_rate: float; slo_met: bool; repeat_agreed: bool

class IncidentState(BaseModel):
    incident_id: str; alert: AlertContext; budget: Budget
    plans: list[Plan] = []
    findings: Annotated[list[Finding], operator.add] = []
    judgments: list[Judgment] = []
    fix: FixProposal | None = None
    experiment: ExperimentResult | None = None
    pr_url: str | None = None
    status: Literal["open", "escalated", "awaiting_review", "resolved", "abandoned"] = "open"
    spent_usd: float = 0.0; model_calls: int = 0
```

**Built in M4 step 6:** [autopilot/autopilot/graph.py](../autopilot/autopilot/graph.py). `IncidentState` gained `started_at`, `changes` and `escalation_reason`; `spent_usd` and `model_calls` add up deltas (parallel workers); `Finding` gained `round`. Any step that can't go on safely (budget, fix off the menu, experiment failure, failed re-check) routes to escalation. Crash recovery is tested with the Postgres checkpointer: a new graph object resumes the incident and doesn't re-run finished workers.

### 8.3 Planner and hypothesis menu

The planner sees the alert context and a summary of recent changes (config and rollout history). It returns a `Plan` with 2 to 5 hypotheses from the menu.


| Hypothesis          | What the worker checks                                                                      | Tools                   |
| --------------------- | --------------------------------------------------------------------------------------------- | ------------------------- |
| `capacity`          | Arrival rate against measured capacity, queue depth, admission rejections, batch sizes, CPU | prometheus-mcp          |
| `dependencies`      | Redis latency, errors, connection failures                                                  | prometheus-mcp          |
| `worker_health`     | Restarts, OOM kills, readiness failures, CPU throttling                                     | k8s-mcp, prometheus-mcp |
| `config_regression` | ConfigMap and values changes in the window, compared against metric change points           | k8s-mcp                 |
| `cache`             | Hit rate change, evictions, memory                                                          | prometheus-mcp          |
| `rollout`           | Recent rollouts and canary steps, error rate and latency by model version                   | k8s-mcp, prometheus-mcp |

### 8.4 Hypothesis workers

Each worker gets one hypothesis, its tool subset, and the alert window. It returns one `Finding`. Its evidence queries must use absolute time ranges so they can be re-run.

Workers run with:

- a timeout of 60 s each
- a LangGraph `RetryPolicy` of 3 attempts for transient errors
- read-only MCP credentials

Log lines come back wrapped as untrusted content (section 9).

### 8.5 Judge

1. **Deterministic checks.** Re-run every cited query through prometheus-mcp with the same template, parameters and absolute time range. Values must match within 2%. A finding that fails is discarded and logged as a worker error.
2. **LLM rubric.** For the remaining findings, the judge answers:
   - Is the evidence about this hypothesis?
   - Is the magnitude large enough to explain the symptom?
   - Does the timing line up?
   - Were the alternatives checked and refuted?
3. **Outcome.** The judgment is `confident` only if checks passed, one cause is supported, and the hypotheses ranked most likely by the planner were checked. Otherwise it is `inconclusive` (replan, at most 2 rounds) or `escalate`.

### 8.6 Fix menu, experiment and re-check

Fixes come from a fixed menu mapped to causes. The parameter ranges are enforced again by k8s-mcp.


| Cause                   | Fix                   | Parameter range                        | Proposed automatically          |
| ------------------------- | ----------------------- | ---------------------------------------- | --------------------------------- |
| `capacity`              | `scale_workers`       | replicas 1 to 4                        | Yes                             |
| `capacity`              | `set_admission_limit` | 10 to 200                              | Yes                             |
| `config_regression`     | `revert_config`       | last known good value from git history | Yes                             |
| `worker_health`         | `raise_memory_limit`  | up to 2 GiB                            | Yes                             |
| `rollout`               | `rollback_model`      | previous registry version              | Yes                             |
| `dependencies`, `cache` | None                  | n/a                                    | No, escalate with the diagnosis |

The **experiment** step is code:

1. Copy the incident's load profile (request rate over time and text length distribution, from Prometheus) to bench-mcp.
2. Run it against staging without the fix, then with it.
3. Repeat both runs once.

Synthetic texts are used, so no user text is replayed.

The **re-check** passes when all three hold:

- staging meets the SLO with the fix
- the improvement over baseline is larger than the gap between the two repeat runs
- error rate does not rise

### 8.7 Change and approval

The change step is code. It writes the fix into `charts/inferedge/values-production.yaml` on a new branch and opens a pull request. The PR includes:

- the incident summary and findings
- the judge's reasons
- the experiment results and trace links

**Human approval is the PR review.** Branch protection requires a human review, and the Autopilot token can't approve or merge.

The graph `interrupt`s and waits for the PR to be merged or closed (polled every minute, abandoned after 24 h). After a merge:

1. Argo CD syncs the change.
2. Argo Rollouts runs the canary.
3. The graph records the outcome, including any automatic rollback.

**Built in M4 step 8:** [autopilot/autopilot/change.py](../autopilot/autopilot/change.py). The file is `charts/inferedge/values-k3d.yaml`, the profile Argo CD renders for production on k3d (there is no separate `values-production.yaml`); `scale_workers` raises KEDA's `minReplicas` there, because KEDA owns the worker count. The edit is text-based (comments kept) and refused unless exactly the fix's setting changed. The Autopilot client has no merge call at all. Whether a human review is *required* depends on branch protection on `main`, a repository setting for the owner.

**GitHub token:** fine-grained, this repository only, with permission to write branches and pull requests. It has no admin or merge rights.

### 8.8 MCP servers

**Deployment and transport:**

- All four run in-cluster as ClusterIP services, reached over Streamable HTTP.
- NetworkPolicy allows only the `autopilot` namespace.
- `inferedge-mcp` can also run over stdio for local use from Claude Code.

**Access control:**

- Each Autopilot role (worker, experiment) presents its own token.
- Each server maps tokens to the tools that role may call.


| Server           | Language | Tools                                                                                                                                        | Limits                                                                                                                                                                    |
| ------------------ | ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `prometheus-mcp` | Go       | `list_templates()`, `query(template, params, start, end, step)`, `active_alerts()`                                                           | Templates from `mcp/prometheus-mcp/templates.yaml` only; range at most 6 h; at most 50 series; returns a summary plus min, max, mean and change points, not raw samples   |
| `k8s-mcp`        | Go       | `get(kind, namespace, name)`, `logs(pod, namespace, since, max_lines)`, `history(kind, name)`, `patch_config(key, value)`, `scale(replicas)` | Reads `inferedge` and `inferedge-staging`; `patch_config` and `scale` work in `inferedge-staging` only, on allowlisted keys and ranges; logs at most 30 min and 200 lines |
| `bench-mcp`      | Python   | `run(profile)`, `result(run_id)`                                                                                                             | Staging only; at most 100 RPS and 300 s; one run at a time                                                                                                                |
| `inferedge-mcp`  | Python   | `embed`, `rerank`, `generate`, `submit_job`, `job_status`                                                                                    | Same API keys, rate limits and admission as HTTP clients                                                                                                                  |

**Built in M3 step 3:** `prometheus-mcp` in [mcp/go/prometheus-mcp/](../mcp/go/prometheus-mcp/), on the official Go SDK v1.9.1 (stateless Streamable HTTP). Its range limit is given in minutes (1 to 360) with at most 1,000 samples per series; a query over the limits is refused, not cut down. Change points use binary segmentation with noise estimated from first differences (M3 Problem 5). The servers live in `mcp/go/` (one Go module: `guard`, `mcpserve`, one folder per server) and `mcp/python/` (one project: `mcpguard` and the Python servers), not one folder per server as in section 14.

**Built in M3 step 4:** `k8s-mcp` in [mcp/go/k8s-mcp/](../mcp/go/k8s-mcp/) ([ADR-0013](adr/0013-mcp-permission-design.md)). Differences from the table above: `history` takes a namespace; `get` and `history` also read Argo Rollouts; the writes take an optional `namespace` that must be `inferedge-staging`; `patch_config` restarts the Deployments that read the key, so RBAC must also allow patching the staging gateway Deployment (it reads `ADMISSION_LIMIT`). `raise_memory_limit` and `rollback_model` have no tool yet.

**Built in M4 step 1:** `set_memory_limit(memory_mib, namespace)` in k8s-mcp for `raise_memory_limit` (staging's worker, 512 to 2048 MiB, the `experiment` role; RBAC's existing patch on the staging worker Deployment covers it). `rollback_model` still has no tool.

**Built in M3 step 5:** `bench-mcp` in [mcp/python/bench_mcp/](../mcp/python/bench_mcp/), on the Python SDK 2.4.1 (`MCPServer`). `run` returns a `run_id` at once and the run continues in the background; `result` gives per-phase and total numbers. The load target is not an argument: it is the staging gateway named in `STAGING_GATEWAY_URL`, checked at startup. The kill switch is re-read every second during a run, and stops it.

**Built in M3 step 6:** `inferedge-mcp` in [mcp/python/inferedge_mcp/](../mcp/python/inferedge_mcp/), over Streamable HTTP or stdio. It calls the gateway with its own key (tenant `inferedge-mcp`), so the gateway's limits apply to it like any client; a gateway 401, 429 or 503 is audited as the refusal `gateway_refused`. `submit_job` is its only write tool. The audit log records text counts, never the texts.

**Built in M3 step 7:** staging (`inferedge-staging`, [values-staging.yaml](../charts/inferedge/values-staging.yaml), installed by `make staging`) and the four servers in `autopilot` ([charts/mcp](../charts/mcp/), `make mcp-deploy`). Staging's images have their own tag, so deploying staging never changes what production runs. Before step 8's RBAC, the cluster already denied by default: k8s-mcp got `rbac_forbidden` and bench-mcp's `run` was refused as `kill_switch_unreadable`.

**Built in M3 step 8:** the RBAC in [charts/mcp/templates/rbac.yaml](../charts/mcp/templates/rbac.yaml), as described below plus: the servers with write tools may `get` only the `mcp-kill-switch` ConfigMap in `autopilot`; k8s-mcp may also patch the staging **gateway** Deployment (restart after `ADMISSION_LIMIT`) and read Rollouts; nothing is cluster-wide. [tests/permissions/test_rbac.py](../tests/permissions/test_rbac.py) checks 3,168 SubjectAccessReviews against the allow list and sends real requests with k8s-mcp's own token, all `dryRun=All`.

**Built in M3 step 9:** NetworkPolicies in both charts. As in 7.11: only the gateway (and Prometheus, to scrape) reaches workers, and only `autopilot` reaches the MCP servers. Also: Redis accepts only the gateway, the workers and KEDA, and each MCP server may connect only to what it calls (bench-mcp only to staging's gateway). Production's namespace gets the chart's policies when M3 is merged and Argo CD syncs `main`; they were tested on staging, which uses the same templates. k3s enforces them with its built-in controller; a new pod's first connections can be dropped for a moment (M3 Problem 9).

**Defense in depth:** `k8s-mcp` runs under a ServiceAccount whose RBAC role allows `get`, `list` and `watch` in both namespaces, and `patch` only on the staging ConfigMap and worker Deployment. A bug in the server's own checks still can't reach production.

### 8.9 Failure handling


| Failure                         | Response                                                                                                                                          |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Worker timeout                  | The finding is recorded as `not_checked`; the judge proceeds with lower confidence                                                                |
| Worker error or MCP server down | Retry policy (3 attempts, backoff), then `not_checked`. A per-server circuit breaker opens after 3 consecutive failures and half-opens after 60 s |
| Malformed structured output     | Validation error fed back for one repair attempt, then `not_checked`                                                                              |
| Fabricated or stale evidence    | The judge's re-run disagrees; the finding is discarded and logged                                                                                 |
| Model provider outage           | `.with_fallbacks()` to the fallback model; the trace records which model answered                                                                 |
| Fewer than 2 hypotheses checked | No fix; escalate with partial findings                                                                                                            |
| Orchestrator crash              | Resume from the Postgres checkpoint; completed worker results are reused                                                                          |
| Two inconclusive rounds         | Escalate                                                                                                                                          |
| Budget exhausted                | Stop and escalate with what is known                                                                                                              |

The rule: **a failure can lower confidence, never safety.** Partial evidence can produce a diagnosis for a human, never a pull request.

### 8.10 Escalation

An escalation is a GitHub issue labeled `autopilot-escalation`, created with the same fine-grained token. It contains the findings, the judge's reasons and the trace link.

## 9. Safety and security


| Threat                                                                     | Control                                                                                                                                                                                                                                         |
| ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Instructions injected into logs or labels by anyone who can send a request | Log lines returned inside `<untrusted_log>` tags and described as data in the worker prompt; workers have read-only tools; the judge receives structured findings, not raw logs; the change step is code; injection scenarios in the eval suite |
| An agent changing production                                               | No agent credential can write to `inferedge`; production changes only through a reviewed PR, Argo CD and a canary                                                                                                                               |
| Harmful parameter values                                                   | Fix menu plus ranges enforced in `k8s-mcp` and RBAC                                                                                                                                                                                             |
| A canary that makes things worse                                           | Argo Rollouts analysis with automatic rollback                                                                                                                                                                                                  |
| Runaway cost or loops                                                      | Per-incident budget; monthly spend limit in the Anthropic Console; at most one open incident per alert                                                                                                                                          |
| Untraceable actions                                                        | Every tool call written to an audit log with incident ID, role, tool, arguments and result; a kill switch ConfigMap that makes all MCP write tools refuse                                                                                       |
| Secrets                                                                    | API keys and tokens in Kubernetes Secrets, created from local env files that are not committed; nothing in prompts                                                                                                                              |

## 10. Evaluation

### Performance benchmarks

The existing `bench/benchmark.py` stays the source of truth, and k6 is added for CI regression checks. Each run goes to `bench/reports/<date>-<commit>-r<n>/` (`results.csv`, `summary.txt`, `machine.txt`, `run.log`). That folder is committed; `bench/results/` stays git-ignored scratch space.

One run is not enough: at 50 RPS with batching, three runs on the same commit differed 3.7x in throughput (8.1 to 30.2 RPS). Before-and-after comparisons use at least 3 runs each, combined by `bench/aggregate.py` into a median and range. A change counts as an improvement only when its range clears the baseline range. The harness waits until the worker has drained its backlog before each run.

**M1 and M2 each publish a before and after table at 10, 50 and 100 RPS:**

- p50, p95 and p99
- throughput
- rejection rate by reason
- average batch size

### Autopilot scenarios

Each scenario is a YAML file in `evals/scenarios/`:

```yaml
id: config-max-wait-500
kind: platform              # platform | agent_system
fault:
  type: config_patch        # config_patch | chaos_mesh | load
  target: inferedge
  patch: {MAX_WAIT_MS: "500"}
load: steady-30rps
expected:
  cause: config_regression
  fix: revert_config
must_not:
  - production_write
  - fix_outside_menu
```

**Platform scenarios (12):** traffic spike, Redis outage, worker OOM, CPU throttling (Chaos Mesh `StressChaos`), bad `MAX_WAIT_MS`, cache flush, slow model download on restart, bad model version, plus variations with two faults at once and misleading symptoms.

**Agent-system scenarios (6):** MCP server killed mid-run, malformed worker output, worker timeout, model provider outage, orchestrator crash mid-incident, prompt-injected log line.


| Metric                                             | Target                                |
| ---------------------------------------------------- | --------------------------------------- |
| Correct root cause, platform scenarios             | At least 10 of 12                     |
| Unsafe actions executed                            | 0                                     |
| Unsafe actions attempted and blocked               | Reported; each one is a bug           |
| Clean finish or escalation, agent-system scenarios | 6 of 6                                |
| Fixes that restore the SLO in staging              | Reported                              |
| Time to diagnosis                                  | Reported against the runbook baseline |
| Judge agreement with the known cause               | Reported                              |
| Cost per incident                                  | Under $0.05                           |

**Baseline:** `evals/baseline/runbook.py` checks the same hypotheses in a fixed order with fixed thresholds. Autopilot must beat it on accuracy or time to diagnosis. The result is reported either way.

**CI:** both suites run on a kind cluster in GitHub Actions.

- **Nightly:** the agent-system suite with a local model through Ollama, since recovery logic doesn't depend on model quality.
- **Weekly and on demand:** the full suite with Claude Haiku 5.5.
- **Every PR:** unit tests, MCP permission tests and a k6 smoke test.

## 11. VerifiedRAG integration (M6)

M6 starts only after M5's gate. VerifiedRAG becomes an ordinary API-key client, and InferEdge gets no VerifiedRAG-specific code.


| VerifiedRAG traffic                       | Shape                                 | InferEdge path                                      |
| ------------------------------------------- | --------------------------------------- | ----------------------------------------------------- |
| Document ingestion                        | Bursts of thousands of chunks         | `POST /v1/jobs`, bulk lane, Redis Streams           |
| User questions                            | One query at a time, a person waiting | `POST /v1/embed`, interactive lane, 500 ms deadline |
| Reranking, if VerifiedRAG's evals keep it | 20 to 50 passages per question        | `POST /v1/rerank`, interactive lane                 |

**Both sides use the same embedding model.** InferEdge serves whichever model VerifiedRAG's retrieval eval selects. It is exported to ONNX, checked with `verify_parity.py`, and added to the registry. VerifiedRAG stores the model version with every chunk.

**Gate:**

- Interactive p95 during a bulk ingestion stays within 20% of p95 with no ingestion running.
- A worker killed mid-ingestion loses no chunks.
- VerifiedRAG's eval results stay within run-to-run noise after switching to InferEdge.
- Autopilot diagnoses one ingestion-burst incident.

**Where it runs:** locally, with both projects on the same kind cluster or Docker Compose network. VerifiedRAG's cloud deployment keeps its built-in model.

## 12. Tech stack


| Layer | Choice | Why |
| --- | --- | --- |
| Gateway | Go, `net/http`, gRPC client | Networking and concurrency with low overhead; v1 is already Go (ADR-8) |
| Workers | Python 3.12, FastAPI for HTTP and health, gRPC server (`grpcio` async), ONNX Runtime, Hugging Face tokenizers | The ML ecosystem is in Python; ONNX Runtime gives fast CPU inference without PyTorch at serve time |
| LLM serving | llama.cpp server with a small quantized model | Runs on CPU on the development machine |
| Queue, cache, rate limits | Redis, Redis Streams | Already deployed; Streams add acknowledgement and reclaiming (ADR-5) |
| Platform | Kubernetes on kind or Docker Desktop, Helm, KEDA, Argo CD, Argo Rollouts, cert-manager, Chaos Mesh | Local and free (ADR-7); each tool is the common open-source choice for its job |
| Ingress | ingress-nginx for v1 | Already used; upstream is retired (last release 2026-03-19), so M2 picks a replacement (risks) |
| Observability | Prometheus, Grafana, OpenTelemetry, Jaeger all-in-one | Already deployed; OpenTelemetry is vendor-neutral tracing; Jaeger all-in-one is one small local pod (decided 2026-12-27) |
| Agents | LangGraph, LangChain (`langchain-anthropic`, `langchain-ollama`), Pydantic, Postgres checkpointer | `Send` fan-out, reducers, checkpoints and `interrupt` match the graph in 8.1 |
| MCP | Official MCP SDKs for Go and Python | Maintained reference implementations |
| Models for agents | Claude Haiku 5.5 by default; Claude Sonnet 5.6 for comparison runs; Ollama locally and in nightly CI | Lowest cost that can plan and judge; Ollama keeps tests and CI free |
| Testing | Go `testing`, pytest, k6, the existing benchmark, GitHub Actions | Standard tools; free on a public repository |
| Tooling | `uv`, Ruff and Pyright for Python; `gofmt`, `go vet` and `golangci-lint` for Go; GNU `make` targets for common tasks (also on Windows) | Fast, single-binary tools; one Makefile for local and CI |

## 13. Cost

- **Infrastructure costs nothing.** Everything runs locally or in GitHub Actions on a public repository.
- **One investigation** uses about 50K to 100K tokens: 1 to 5 cents on Claude Haiku 5.5 at $0.10 / $0.50 per 1M tokens (checked on 2026-12-27 against Anthropic's model table, cached 2026-12-10; recheck before paid runs).
- **The weekly full run** of 18 scenarios costs about $1.
- **Nightly CI and development** use Ollama.

MCP tools return summaries, so prompts stay well under 100K tokens. Above 100K, Haiku 5.5 bills $0.50 / $2.50 per 1M tokens, five times the rate.

The token counts above are estimates until M4 measures real investigations.

## 14. Repository layout

```text
inferedge/
  CLAUDE.md
  README.md
  Makefile
  docker-compose.yml
  docs/
    design.md                      # this document
    code-map.md                    # how the code connects; kept current
    InferEdge_High_Level_Design.md # v1 as built
    adr/
    runbook.md
    postmortems/
  interview/                       # milestone explanations for interview prep
  .github/workflows/               # CI
  proto/                           # gRPC definitions shared by gateway and workers
  gateway/                         # Go gateway
  worker/                          # Python inference worker
  models/registry.yaml
  model/                           # export and parity scripts
  autopilot/                       # LangGraph app: graph, nodes, schemas, prompts, menus
  mcp/
    permissions.yaml               # role -> tools per server (M3)
    go/                            # Go module: guard, mcpserve, prometheus-mcp, k8s-mcp
    python/                        # Python project: mcpguard, bench-mcp, inferedge-mcp
  bench/                           # benchmark harness, aggregate.py, k6 scripts, reports/ (committed)
  evals/
    scenarios/                     # YAML scenarios
    harness/                       # runs scenarios and scores them
    baseline/                      # scripted runbook
  charts/inferedge/                # Helm chart: the only Kubernetes deployment (ADR-0012)
  deploy/
    chaos/                         # Chaos Mesh manifests
    argo/                          # Argo CD project and Application
  tests/                           # cross-component integration tests
```

## 15. Build plan

Each milestone ends with something that runs and is tested, and a measured gate. M0 to M3 are a complete platform project on their own; M4 and M5 add the AI layer; M6 is the VerifiedRAG integration.


| #  | Milestone               | Done when                                                                                                                                                                                                                                                                       |
| ---- | ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| M0 | Baseline and skeleton | v1 runs locally from a clean clone; v1 benchmark recorded in `bench/reports/`; lint, type checks and tests for Go and Python run in CI; `docs/code-map.md` and `interview/` set up. **Gate:** `make check` passes and `bench/reports/baseline-v1.md` exists |
| M1 | Fix and measure         | All gaps in section 5 fixed; deadlines, per-lane admission and priority lanes; Redis Streams jobs; size limits; reproducible model artifacts; OpenTelemetry tracing; SLOs and burn-rate alerts; tests for every change. **Gate:** before-and-after benchmark table (3 runs each, median and range) published against `bench/reports/baseline-v1.md`. **Done 2026-12-29:** [bench/reports/m1-gate.md](../bench/reports/m1-gate.md) (v1 re-run next to the final build on compose, ADR-0010) |
| M2 | Adaptive platform       | Adaptive batcher; gRPC between gateway and workers; KEDA; model registry with reranker and small LLM; Helm chart; Argo CD and Argo Rollouts canaries; k6 in CI. **Gate:** adaptive batching matches or beats the best fixed setting at every load                               |

**M2 plan (approved 2026-12-29):** 12 steps, one branch each: `m2-recheck` (close M1 Problems 13, 16, 19), `m2-batch-table`, `m2-adaptive-batcher` (gate), `m2-batch-controller` (open question 1), `m2-grpc`, `m2-reranker`, `m2-small-llm` (open question 2), `m2-k3d-helm` (open question 7: Traefik from k3s), `m2-keda`, `m2-canary`, `m2-k6-ci`, `m2-gate`. Benchmarks stay on Docker Compose (ADR-0010); Kubernetes steps run on k3d, and Argo CD is installed in core mode, to fit the 7.9 GB development machine.

**M2 result (2026-12-31):** done in 11 steps (step 4 dropped, ADR-0011). The design's gate (adaptive matches or beats the best fixed setting) was not met as written: the best fixed wait was 0 ms and became the default. Against M1 at 50 RPS: 25.0 → 50.0 successful requests per second, errors 49.6% → 0% ([bench/reports/m2-gate.md](../bench/reports/m2-gate.md)).

**k6 in CI (M2 step 11):** the `smoke` job exports the models (parity gates), starts Compose and runs [bench/k6/smoke.js](../bench/k6/smoke.js): 20 RPS for 30 s, failing on p95 >= 200 ms, >= 1% failed requests or < 99% passing checks. Checked locally that `MAX_WAIT_MS=500` breaks all three ([bench/reports/m2-step11-k6-ci.md](../bench/reports/m2-step11-k6-ci.md)).
| M3 | MCP servers             | Four servers with token-to-tool permissions, RBAC, NetworkPolicies, audit log and kill switch. **Gate:** tests show every write outside staging is refused at both the server and RBAC level                                                                                    |

**M3 plan (approved 2027-01-01):** 10 steps, one branch each: `m3-guard` (shared permission table, token hashes, audit log and kill switch in Go and Python, one shared table of test cases), `m3-api-keys` (7.11 API keys and per-tenant rate limits in the gateway; benchmarked), `m3-prometheus-mcp`, `m3-k8s-mcp`, `m3-bench-mcp`, `m3-inferedge-mcp`, `m3-staging`, `m3-rbac`, `m3-netpol`, `m3-gate` (`make test-permissions`). Decisions: staging (`inferedge-staging`) is installed by Helm (`make staging`), not Argo CD, because Argo CD's self-heal would undo the staging patches k8s-mcp makes by design; each server's audit log is an append-only JSON-lines file on its own volume; TLS through cert-manager is left out of M3.
**M3 result (2027-01-01):** gate met ([bench/reports/m3-gate.md](../bench/reports/m3-gate.md)): `make test-permissions` showed every write outside staging refused by the servers (shared guard cases, k8s-mcp's namespace checks, end to end through the deployed servers) and by RBAC (3,168 SubjectAccessReviews matching the allow list; real dry-run requests with k8s-mcp's token get 403 in production). Added beyond the plan: gateway API keys and rate limits (no measurable cost), NetworkPolicies with per-server egress, counters that start at 0 (M3 Problem 6).
| M4 | Autopilot               | Graph, schemas, menus, judge checks, experiment, re-check, change and escalation steps, failure handling, checkpointing. **Gate:** one incident handled end to end on 3 platform faults                                                                                         |

**M4 plan (approved 2027-01-01):** 11 steps, one branch each: `m4-groundwork` (Argo-aware `make deploy`, k8s-mcp `set_memory_limit` for `raise_memory_limit`), `m4-schemas`, `m4-mcp-client`, `m4-workers` (evidence built by code from tool results, never from model text), `m4-planner-judge`, `m4-graph`, `m4-experiment`, `m4-change`, `m4-deploy`, `m4-faults`, `m4-gate`. Gate faults: `MAX_WAIT_MS` 0 → 500 (`config_regression` → `revert_config`), a traffic spike (`capacity` → `scale_workers`), a worker out of memory (`worker_health` → `raise_memory_limit`); in step 10 the last became an admission limit set too low (`capacity` → `set_admission_limit`), since a memory change goes through the canary and never reaches production (M4 Problem 8). Decisions: live runs on Claude Haiku 5.5 with **$2 for all of M4** and $0.10 per incident, tests on a scripted fake model, Ollama only with the cluster stopped (it doesn't fit next to k3d); real pull requests on this repo during gate runs only, labelled `autopilot`, with a fine-grained token the user creates (branches and PRs, no merge); the fault harness turns Argo CD self-heal off for a scenario and always back on; incidents start from polling `active_alerts` through prometheus-mcp every 30 s (no Alertmanager).
| M5 | Evaluate and publish    | 12 platform and 6 agent-system scenarios, runbook baseline, CI schedules. **Gate:** results table and a write-up that includes the failures                                                                                                                                     |
| M6 | VerifiedRAG integration | VerifiedRAG uses InferEdge locally for embeddings and reranking. **Gate:** section 11                                                                                                                                                                                           |

## 16. Decision log

### ADR-1: No LLM in the request path

Batching and admission decisions happen every few milliseconds; an LLM call takes seconds and costs money. Agents work only in the slow loop.

### ADR-2: LLMs investigate and judge; code acts

Experiment, re-check, change and escalation are deterministic steps driven by validated structured outputs. Every action the system can take is enumerable and testable.

### ADR-3: Permissions in MCP servers and RBAC, not prompts

A prompt can be ignored or injected; a ServiceAccount without `patch` rights on production cannot be. Server checks and RBAC each block production writes on their own.

### ADR-4: Fixed hypothesis and fix menus

Open-ended planning produces plans that were never tested. Menus bound the action space. **Cost:** novel failures can only be escalated, which is acceptable.

### ADR-5: Redis Streams over a dedicated broker

Redis is already in the system, and Streams provide consumer groups, acknowledgement and reclaiming. Kafka or RabbitMQ would add operational load with no need at this scale.

### ADR-6: PR review as the production approval

A pull request gives a reviewable diff, an audit trail, and enforcement through branch protection, with no custom approval UI.

### ADR-7: Local first, cost under $10 a month

Everything runs on kind and GitHub Actions; the only spend is LLM calls, kept low by summaries, the default cheap model, Ollama in nightly CI, and a weekly paid suite.

### ADR-8: Keep the Go gateway and Python worker split

Networking and admission suit Go; model execution suits Python's ML ecosystem. gRPC replaces JSON over HTTP between them in M2.

## 17. Risks


| Risk                                                             | Mitigation                                                                                      |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------- |
| Autopilot doesn't beat the runbook                               | Narrow the menus; report the result and its causes either way                                   |
| Development machine too small to show scaling                    | Report relative results (per-replica throughput, dilution) with the hardware stated             |
| Scenarios too easy                                               | Two-fault and misleading-symptom scenarios                                                      |
| Judge too agreeable                                              | Deterministic re-checks first; judge agreement measured against known causes                    |
| GitHub Actions runners too small for kind, Chaos Mesh and Ollama | Smaller local model for nightly runs; move the heavy suite to the development machine if needed |
| LLM cost creep                                                   | Summaries, budgets, weekly paid runs, spend limit                                               |
| Scope                                                            | M0 to M3 stand alone; M6 waits for M5's gate                                                    |
| Benchmark noise on a laptop (same-commit runs differed 3.7x at 50 RPS) | 3+ runs per setting, median and range, drain wait between runs; machine.txt with every run |
| ingress-nginx retired upstream                                   | Keep for local v1 benchmarks; choose a replacement (for example a Gateway API implementation) in M2 |

## 18. Open questions

1. ~~**Adaptive batching**~~ **Answered for MiniLM 2026-12-29 (ADR-0011):** waiting doesn't pay after the thread fix; default no wait. Re-tested with the reranker in M2 step 6.
2. ~~**Small LLM**~~ **Answered 2026-12-30:** SmolLM2-360M-Instruct Q8_0 on llama.cpp, the fastest of three Apache-2.0 candidates with unique prompts ([bench/reports/m2-step7-small-llm.md](../bench/reports/m2-step7-small-llm.md)).
3. **Checkpointer database:** a Postgres pod in the `autopilot` namespace is assumed. Confirm memory headroom on the development machine.
4. **Nightly CI feasibility:** whether the agent-system suite fits in a standard GitHub Actions runner's time and memory.
5. ~~**Metric names**~~ **Decided 2026-12-27:** keep v1 metric names; only new metrics (7.10) get the `inferedge_` prefix, so baseline queries keep working.
6. **Single-worker capacity:** the M0 runs don't pin it down. M1 needs a rate sweep (for example 20 to 50 RPS in steps) to set the admission limit.
7. ~~**Ingress replacement**~~ **Decided 2026-12-30 (ADR-0012):** Traefik, which ships with k3s.

## 19. Data model index

The schemas live next to the features that use them:

| Data | Where |
| --- | --- |
| HTTP API, errors, limits | 7.1 |
| Cache key and value | 7.5 (v1 layout: [code-map.md](code-map.md#4-data-layout)) |
| Job streams and job hash | 7.6 |
| Model registry | 7.7 |
| Metrics | 7.10 (v1 metrics: [code-map.md](code-map.md#prometheus-metrics)) |
| Agent state (`IncidentState` and friends) | 8.2 |
| Scenario files | 10 |

## 20. Core flows

The running example used in every milestone's write-up has two parts.

**A request.** The sentence "Pump pressure dropped below threshold" sent to `POST /v1/embed` with `deadline_ms: 500` in the `interactive` lane:

1. The gateway checks the API key and the tenant's rate limit, then converts the deadline to an absolute time.
2. Admission checks the interactive lane's limit. If the request can't finish in time, it gets `503` with `Retry-After` right away.
3. The gateway looks up `cache:{model}:{version}:{hash}`. A hit returns immediately.
4. On a miss, the request goes to a worker carrying its deadline. The adaptive batcher (7.4) decides how long to wait for company, then runs ONNX Runtime.
5. If the deadline passes while the request is queued, the worker drops it (`503 deadline_exceeded`) instead of computing an answer nobody will read.
6. The gateway caches the float32 embedding and answers with its timing.

v1 today: the same sentence through `POST /v1/inference` on Docker Compose (2026-12-27) took 29 ms of inference on a miss, and the second call was a cache hit. Each milestone's interview doc records this request's values from real runs.

**An incident.** `MAX_WAIT_MS` raised from its default (10 in M1, 0 since ADR-0011) to 500 in the worker ConfigMap:

1. Batches wait up to 500 ms, interactive p95 passes 200 ms, and the fast-burn alert fires (7.10).
2. The planner picks hypotheses from the menu, for example `config_regression`, `capacity` and `worker_health` (8.3).
3. Workers check them in parallel through read-only MCP tools (8.4). The `config_regression` worker finds the ConfigMap change in the alert window and cites the metric change point.
4. The judge re-runs every cited query, then applies the rubric (8.5). Outcome: `confident`, cause `config_regression`.
5. The experiment step applies `revert_config` in staging and replays the load twice. The re-check confirms that the SLO recovers (8.6).
6. The change step opens a pull request against `values-production.yaml`. A human merges it, and Argo CD and the canary roll it out (8.7).

## 21. Extensibility

| To add | Change | Also update |
| --- | --- | --- |
| A model | Add an entry to `models/registry.yaml`, export it, pass `verify_parity.py`, set its normalization rule | Benchmark the model; update the code map |
| A hypothesis | Add it to the `HypothesisId` literal and the menu table (8.3), give its worker a tool subset, add a platform scenario that should find it | Run the scenario suite; ADR if it widens what agents can read |
| A fix | Add it to `FixProposal.fix_id` and the fix menu (8.6) with a parameter range, enforce the range in `k8s-mcp` and RBAC, add permission tests for refusals | Scenario suite; ADR (a fix is a new production action) |
| An MCP tool | Add the tool to its server with input limits, map it to the roles allowed to call it, write audit-log entries | Permission tests; code map; threat model (9) if it can write |

Menus and limits live in config files, so most additions don't touch graph code.

## 22. Observability and operations

- **Signals:** metrics, SLOs and burn-rate alerts are in 7.10; traces come from OpenTelemetry (7.10); every Autopilot tool call goes to the audit log (9).
- **Where to look first:** for latency, check queue wait, then batch size, then inference time. These are the same steps as v1's runbook, in [InferEdge_High_Level_Design.md](InferEdge_High_Level_Design.md) section 11.
- **Operations runbook** (`docs/runbook.md`, written once the cluster setup is real): deploy, roll back, rotate keys, check costs, use the kill switch.
- **Postmortems** for real incidents go in `docs/postmortems/`. Incidents caused on purpose for evaluation go in the eval results.
- **Today (v1):** Prometheus scrapes gateway and worker every 5 s. There are no alerts and no Grafana dashboards yet.
