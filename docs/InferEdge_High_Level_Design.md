# InferEdge - High Level Design

## 1. Overview

InferEdge is a distributed ML inference platform designed to serve text embeddings efficiently under different traffic conditions.

The project focuses on a practical systems question:

> **When does dynamic batching improve ML inference throughput enough to justify the extra waiting time it introduces?**

InferEdge separates request handling from model execution so that each part of the system can focus on a different responsibility:

- the **Go API Gateway** handles traffic, caching, overload protection, and API behavior;
- the **Python inference worker** handles model execution;
- **Redis** supports both caching and background jobs;
- **Prometheus** collects system and inference metrics;
- **Kubernetes** runs and connects the services.

The current deployment runs on local Docker Desktop Kubernetes using CPU inference.

---

## 2. Goals

The main goals of InferEdge are to serve ML inference through a clean service boundary, separate API traffic handling from model execution, improve efficiency under concurrent load using dynamic batching, avoid repeated work through caching, support immediate and background workloads, protect the system from overload, measure system behavior, and deploy the complete system on Kubernetes with observability.

## 3. Non-Goals

InferEdge is intentionally not a full production ML platform. The current version does not provide GPU inference, multi-region deployment, semantic caching, exactly-once job processing, authentication, production-grade persistent queues, multi-node Kubernetes, automatic model versioning, or large-scale autoscaling.

---

# 4. High-Level Architecture

```mermaid
flowchart LR
    C[Client] --> I[NGINX Ingress]
    I --> G[Go API Gateway]
    G -->|Cache lookup / job state| R[(Redis)]
    G -->|Synchronous inference| W[Python Inference Worker]
    G -->|Queue background job| R
    R -->|Background jobs| W
    W --> M[MiniLM via ONNX Runtime]
    G --> P[Prometheus]
    W --> P
```

The central design decision is to separate **request management** from **model execution**. The gateway owns caching, admission control, routing, job creation, and metrics, while the worker owns tokenization, batching, and inference. This keeps responsibilities clear and allows the gateway and workers to evolve or scale independently.

---

# 5. Main Components

## 5.1 Go API Gateway

The gateway is the public entry point. It validates requests, enforces bounded admission, checks Redis, forwards inference requests to the worker, creates background jobs, and exposes HTTP/cache metrics.

**Why Go?** The gateway is mostly a networking and concurrency service rather than an ML service. Go provides lightweight concurrency, low runtime overhead, and a simple HTTP stack.

## 5.2 Python Inference Worker

The worker owns model-related logic. It tokenizes input, groups requests into batches, runs ONNX inference, returns embeddings, processes background jobs, and exposes inference metrics.

**Why Python?** Python gives direct access to Hugging Face tokenizers and ONNX Runtime, so it is the natural place for model-serving logic.

## 5.3 MiniLM + ONNX Runtime

InferEdge uses `sentence-transformers/all-MiniLM-L6-v2` to produce **384-dimensional embeddings**. The original model was exported to ONNX and checked for output parity before ONNX Runtime became the serving runtime.

**Why ONNX Runtime?** It provides a lightweight, inference-focused CPU runtime and separates serving from the original training framework.

## 5.4 Redis

Redis serves two roles: an **exact-match inference cache** and a **background job queue/state store**. This avoids adding a second infrastructure system just for asynchronous jobs.

## 5.5 Prometheus

Prometheus collects gateway metrics such as request count, latency, cache hits/misses, and rejected requests, plus worker metrics such as inference time, batch size, batch wait time, and queue depth. These metrics help explain *why* performance changes.

## 5.6 Kubernetes

Kubernetes runs the gateway, worker, Redis, and Prometheus. NGINX Ingress exposes the gateway. Kubernetes provides service discovery, health probes, configuration, and rollout management.

---

# 6. Synchronous Inference Flow

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Go Gateway
    participant R as Redis
    participant W as Python Worker
    participant M as ONNX Model

    C->>G: POST /v1/inference
    G->>G: Check admission capacity
    G->>R: Look for cached result

    alt Cache hit
        R-->>G: Cached embedding
        G-->>C: Return response
    else Cache miss
        G->>W: Send text
        W->>M: Run inference
        M-->>W: Embedding
        W-->>G: Embedding
        G->>R: Store result
        G-->>C: Return response
    end
```

The gateway checks Redis before calling the worker because model inference is the expensive operation. A cache hit skips the worker entirely.

---

# 7. Dynamic Batching

Dynamic batching is the main performance feature explored by InferEdge. Instead of running one model execution for every request, the worker waits briefly so several requests can be processed together.

InferEdge uses a **maximum batch size of 16** and a **maximum wait time of 10 ms**. A batch runs when either limit is reached.

```mermaid
flowchart TD
    A[Request arrives] --> Q[Add to batch queue]
    Q --> B{Batch size = 16?}
    B -->|Yes| I[Run ONNX inference]
    B -->|No| T{Waited 10 ms?}
    T -->|No| Q2[Collect more requests]
    Q2 --> B
    T -->|Yes| I
    I --> S[Split batch outputs]
    S --> R[Return each result]
```

### Why batching is a tradeoff

At low traffic, a request may wait for other requests that never arrive, so batching can add latency without increasing efficiency. At higher traffic, larger batches form and multiple requests share one model execution.

| Offered Load | Avg Batch Size | Throughput Change | p95 Change |
|---|---:|---:|---:|
| 10 RPS | 1.04 | -0.12% | +36.40% |
| 50 RPS | 11.88 | +60.18% | -33.01% |
| 100 RPS | 15.25 | +55.04% | +2.86% |

At **10 RPS**, batching mostly added waiting. At **50 RPS**, enough concurrent traffic existed to form useful batches. At **100 RPS**, batches were nearly full but the single-worker system was severely overloaded.

> **Key conclusion:** dynamic batching is workload-dependent rather than universally beneficial.

---

# 8. Redis Caching Design

Before a lookup, the gateway normalizes text by trimming spaces, collapsing repeated spaces, converting to lowercase, and generating a SHA-256 hash. The Redis key is:

```text
cache:{sha256(normalized_text)}
```

Entries expire after one hour.

```mermaid
flowchart LR
    A[Incoming text] --> N[Normalize]
    N --> H[SHA-256]
    H --> R{Redis key exists?}
    R -->|Yes| C[Return cached embedding]
    R -->|No| W[Call inference worker]
    W --> S[Store embedding in Redis]
    S --> O[Return response]
```

**Why exact-match caching?** A semantic cache would usually require generating an embedding before deciding whether two sentences are similar. That would perform the expensive work the cache is meant to avoid.

A benchmark with roughly 70% repeated and 30% unique inputs produced a **68.6% cache-hit rate**, **3.29 ms p50 latency**, and **49.98 RPS achieved throughput at 50 offered RPS**.

---

# 9. Asynchronous Job Flow

InferEdge supports background inference for work that does not need an immediate response.

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant W as Worker

    C->>G: POST /v1/jobs
    G->>R: Store queued job
    G->>R: Push to jobs:queue
    G-->>C: Return job_id

    W->>R: Wait for job
    R-->>W: Job payload
    W->>R: status = running
    W->>W: Run inference
    W->>R: status = completed + result

    C->>G: GET /v1/jobs/{id}
    G->>R: Read job state
    G-->>C: Return status/result
```

Synchronous inference is best when the caller needs the result immediately. Asynchronous jobs are useful when work can happen in the background, such as processing many records.

---

# 10. Admission Control

The gateway limits how many requests can be admitted at one time. If capacity is exhausted, new requests receive `503 Service Unavailable` instead of being allowed to accumulate without bound.

```mermaid
flowchart TD
    A[New request] --> C{Capacity available?}
    C -->|Yes| P[Process request]
    C -->|No| R[Return HTTP 503]
```

The current implementation behaves as a limit on concurrent admitted requests rather than a separate waiting queue.

---

# 11. Observability

HTTP latency by itself does not explain the cause of a slowdown. InferEdge therefore measures both the gateway and inference layer.

```text
High p95 latency
        ↓
Check worker queue depth
        ↓
Check average batch size
        ↓
Check inference duration
        ↓
Determine whether delay comes from
queueing, inference, or overload
```

Important measurements include p50/p95/p99 latency, achieved throughput, batch size, batch wait time, queue depth, cache hit rate, and rejected requests.

---

# 12. Benchmark Design

The project includes a Python benchmark using `asyncio` and `aiohttp`. It tests 10, 50, and 100 RPS and compares ONNX without batching, ONNX with batching, and a cache-heavy workload.

The script automatically switches batching on/off, restarts the Kubernetes worker, waits for readiness, sends open-loop traffic, reads Prometheus metrics, and writes CSV plus summary results.

**Why open-loop traffic?** New requests keep arriving at the configured rate even if previous requests are still slow. At 50 RPS, for example, the benchmark attempts to launch about one request every 20 ms. This makes queueing and overload visible.

---

# 13. Key Benchmark Results

At **50 offered RPS**:

- no-batching throughput: **24.20 RPS**
- batching throughput: **38.76 RPS**
- throughput improvement: **60.18%**
- no-batching p95: **9009.12 ms**
- batching p95: **6034.98 ms**
- p95 reduction: **33.01%**
- average batch size: **11.88**

At **10 RPS**, average batch size was only **1.04**, throughput was essentially unchanged, and p95 latency increased by **36.40%**.

At **100 RPS**, average batch size reached **15.25/16**, but p95 remained around nine seconds, indicating severe saturation. This should not be interpreted as the exact maximum capacity of the system.

---

# 14. Important Design Decisions

### 1. Separate gateway and worker
**Reason:** request-handling concerns and ML concerns are different. This creates clearer responsibilities and a cleaner path for independent scaling.

### 2. Use dynamic batching
**Reason:** several inputs can share one model execution. **Tradeoff:** requests may wait briefly for a batch to form.

### 3. Use exact Redis caching
**Reason:** repeated inference work can be skipped completely. **Tradeoff:** semantically similar but differently worded text will miss the cache.

### 4. Use Redis for background jobs
**Reason:** Redis was already part of the system and was sufficient for a simple async workflow. **Tradeoff:** it does not provide the guarantees of a dedicated message broker.

### 5. Use bounded admission
**Reason:** overload should be controlled instead of allowing unlimited backlog. **Tradeoff:** requests may be rejected during saturation.

### 6. Benchmark batching instead of assuming it helps
**Reason:** the benefit depends on request rate. The benchmark showed that the same optimization can hurt at low load and help at higher load.

---

# 15. Scaling the System

The current deployment uses one worker, but the architecture can scale horizontally.

```mermaid
flowchart LR
    C[Clients] --> G[Gateway]
    G --> W1[Worker 1]
    G --> W2[Worker 2]
    G --> W3[Worker 3]
    G --> R[(Redis)]
```

Possible improvements include multiple worker and gateway replicas, Horizontal Pod Autoscaling, queue-depth or latency-based scaling, and a dedicated job broker for larger background workloads.

A subtle tradeoff is that batching happens inside each worker. If traffic is spread across too many workers at low load, each worker may receive fewer simultaneous requests and form smaller batches.

> **More workers increase parallel capacity, but can reduce the batch size seen by each worker.**

---

# 16. Reliability and Production Improvements

The current system includes Kubernetes health probes, failed async-job states, bounded admission, request error handling, and Prometheus visibility.

A production version would add retries with backoff, dead-letter handling, persistent job infrastructure, Redis high availability, multiple worker replicas, distributed tracing, authentication, TLS, and stronger timeout policies.

---

# 17. Interview Summary

> I built InferEdge to study how an ML inference service behaves under concurrent traffic. I separated request handling into a Go gateway and model execution into a Python ONNX worker. I added Redis caching, asynchronous jobs, admission control, Prometheus metrics, and Kubernetes deployment. The main optimization was dynamic batching, where the worker collects requests for up to 10 ms or until a batch reaches 16. I then benchmarked the system at different traffic levels. At low traffic batching added latency because batches stayed near size one, but at 50 RPS the average batch grew to about 12 and achieved throughput improved by about 60% while p95 latency under overload dropped by about 33%. The main lesson was that batching is workload-dependent rather than universally beneficial.

---

# 18. Interview Questions to Be Ready For

Be ready to explain why the gateway and worker are separate, why Go and Python were chosen, what ML inference is, why ONNX Runtime was used, how dynamic batching works, why batching can increase latency, why 50 RPS behaved differently from 10 RPS, what happened at 100 RPS, why Redis was used, why caching is exact rather than semantic, why async jobs exist, what admission control does, why Kubernetes and Prometheus were included, how you would scale the worker layer, and what you would change for production.

---

# 19. Numbers Worth Remembering

| Item | Value |
|---|---:|
| Embedding size | 384 |
| Maximum batch size | 16 |
| Maximum batch wait | 10 ms |
| Cache TTL | 1 hour |
| 10 RPS average batch size | 1.04 |
| 50 RPS average batch size | 11.88 |
| 50 RPS throughput improvement | 60.18% |
| 50 RPS p95 reduction | 33.01% |
| 100 RPS average batch size | 15.25 |
| Cache hit rate | 68.60% |
| Cache-heavy p50 latency | 3.29 ms |

---

# 20. Final Takeaway

InferEdge is not mainly about MiniLM. The model is the workload. The real project is the **system around the model**: how requests enter the system, how repeated work is avoided, how concurrent work is grouped, how overload is handled, how background work is processed, how the system is deployed, and how performance is measured.

> **An optimization should be evaluated under realistic traffic conditions. Dynamic batching can hurt when traffic is low and provide large benefits once enough concurrent requests exist to form useful batches.**
