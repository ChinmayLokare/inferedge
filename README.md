# InferEdge

InferEdge is a distributed ML inference platform built to explore the tradeoff between **inference throughput and tail latency under concurrent load**.

The project serves MiniLM embeddings through ONNX Runtime using a Python inference worker behind a Go API gateway. It implements dynamic request batching, exact-match Redis caching, asynchronous job processing, bounded admission control, Prometheus observability, and Kubernetes deployment.

The central engineering question behind InferEdge is:

> **Under what traffic conditions does dynamic batching improve inference throughput enough to justify the additional queueing latency?**

Rather than treating batching as universally beneficial, InferEdge benchmarks the system under different request rates and measures how batch formation affects throughput and tail latency.

---

## Architecture

```text
                         Client
                           │
                           │ HTTP
                           ▼
                    inferedge.local
                           │
                           ▼
                  ┌─────────────────┐
                  │  NGINX Ingress  │
                  └────────┬────────┘
                           │
                           ▼
                  ┌─────────────────┐
                  │   Go Gateway    │
                  │                 │
                  │ Admission Ctrl  │
                  │ Redis Cache     │
                  │ Async Job API   │
                  │ Prom Metrics    │
                  └──────┬────┬─────┘
                         │    │
              inference │    │ cache / jobs
                         │    │
                         ▼    ▼
               ┌────────────┐  ┌──────────┐
               │   Python   │  │  Redis   │
               │   Worker   │  │          │
               │            │  │ Cache    │
               │   ONNX     │  │ Job Queue│
               │  Runtime   │  └──────────┘
               │            │
               │  Dynamic   │
               │  Batching  │
               └─────┬──────┘
                     │
                     │ metrics
                     ▼
               ┌────────────┐
               │ Prometheus │
               └────────────┘
```

The system is deployed to a local single-node Kubernetes cluster using Docker Desktop Kubernetes.

NGINX Ingress exposes the gateway through:

```text
http://inferedge.local
```

Internal communication uses Kubernetes Services and DNS:

```text
gateway → http://worker:8000
gateway → redis://redis:6379
worker  → redis://redis:6379
prometheus → gateway:8080/metrics
prometheus → worker:8000/metrics
```

---

## Technology Stack

| Component | Technology |
|---|---|
| API Gateway | Go |
| Inference Worker | Python / FastAPI |
| Model | sentence-transformers/all-MiniLM-L6-v2 |
| Inference Runtime | ONNX Runtime |
| Cache | Redis |
| Async Queue | Redis Lists |
| Metrics | Prometheus |
| Containers | Docker |
| Orchestration | Kubernetes |
| Ingress | ingress-nginx |
| Benchmarking | Python / asyncio / aiohttp |

---

## Model

InferEdge uses:

```text
sentence-transformers/all-MiniLM-L6-v2
```

The model produces **384-dimensional text embeddings**.

The original Hugging Face model is exported to ONNX and executed using:

```text
ONNX Runtime
CPUExecutionProvider
```

The PyTorch and ONNX outputs were validated for numerical parity before ONNX Runtime was integrated into the inference worker.

Mean pooling and L2 normalization are performed after ONNX inference.

---

## API

### Synchronous inference

```http
POST /v1/inference
```

Request:

```json
{
  "text": "Motor bearing vibration detected"
}
```

Response:

```json
{
  "request_id": "...",
  "embedding": [...],
  "inference_ms": 5.72,
  "cache_hit": false
}
```

The returned embedding contains **384 dimensions**.

---

### Create asynchronous job

```http
POST /v1/jobs
```

Request:

```json
{
  "text": "Hydraulic pressure instability detected"
}
```

Response:

```json
{
  "job_id": "...",
  "status": "queued"
}
```

---

### Poll asynchronous job

```http
GET /v1/jobs/{job_id}
```

A job progresses through:

```text
queued → running → completed
```

or:

```text
queued → running → failed
```

Completed jobs contain the generated embedding.

---

### Health

```http
GET /healthz
```

The worker health endpoint reports model, batcher, and async job processor state.

---

### Metrics

```http
GET /metrics
```

Both the gateway and worker expose Prometheus-compatible metrics.

---

# Dynamic Batching

Dynamic batching is the central performance mechanism explored by InferEdge.

Instead of performing one ONNX execution for every HTTP request, concurrent requests are placed into an asynchronous queue.

The worker then waits until either:

```text
MAX_BATCH_SIZE = 16
```

requests have accumulated, or:

```text
MAX_WAIT_MS = 10 ms
```

has elapsed.

The resulting texts are passed to ONNX Runtime in a single inference operation.

Conceptually:

```text
Request A ─┐
Request B ─┤
Request C ─┤
Request D ─┤
           ▼
      Dynamic Batcher
           │
           ▼
     [A, B, C, D]
           │
           ▼
      ONNX Runtime
           │
           ▼
     Batch embeddings
           │
       ┌───┼───┐
       ▼   ▼   ▼
       A   B   C ...
```

Each HTTP handler waits on its own asynchronous Future. Once batch inference completes, the worker splits the batch output and resolves the corresponding request Futures.

Batching can be controlled through:

```text
BATCHING_ENABLED=true
```

or:

```text
BATCHING_ENABLED=false
```

This allows the same ONNX worker to be benchmarked with and without dynamic batching.

---

## Why Dynamic Batching Is a Tradeoff

Batching is not automatically faster.

At low traffic, requests may wait for the batching window without enough concurrent requests arriving to form a useful batch.

At higher traffic, more requests can share a single ONNX inference operation.

Therefore:

```text
Low traffic
    ↓
small batches
    ↓
batch wait adds latency
    ↓
little throughput benefit
```

while:

```text
Higher traffic
    ↓
larger batches
    ↓
fewer / larger ONNX executions
    ↓
higher inference throughput
```

InferEdge was benchmarked specifically to observe this transition.

---

# Redis Exact-Match Cache

InferEdge implements an exact-match response cache in the Go gateway.

Input text is normalized by:

1. Trimming whitespace
2. Collapsing repeated whitespace
3. Converting to lowercase

The normalized value is SHA-256 hashed.

Redis keys follow:

```text
cache:{sha256(normalized_text)}
```

Cached embeddings have a TTL of:

```text
3600 seconds
```

A cache hit bypasses the inference worker entirely.

The cache is intentionally **not semantic**. Rephrased text results in a cache miss because computing semantic similarity would itself require generating an embedding before performing the lookup.

---

# Asynchronous Jobs

InferEdge also supports inference outside the synchronous HTTP request lifecycle.

Jobs are pushed into Redis using:

```text
RPUSH jobs:queue
```

The Python worker consumes jobs using:

```text
BLPOP jobs:queue
```

Job state is stored under:

```text
job:{job_id}
```

with states:

```text
queued
running
completed
failed
```

This demonstrates a second workload pattern alongside synchronous inference without introducing a separate message broker.

---

# Bounded Admission Control

The Go gateway limits how many texts are in flight to the worker at once (M1 step 6). The limit comes from Little's law, measured capacity times a latency target:

```text
INTERACTIVE_CAPACITY_RPS=99.9         # median of 3 rate sweeps (bench/sweep.py), M2 step 3
ADMISSION_LATENCY_TARGET_MS=100       # half the 200 ms SLO, which is for p99
# limit = ceil(99.9 x 0.1) = 10 texts in flight
```

Cache hits don't count, because they never reach the worker. When the limit is reached, new requests are rejected at once with:

```http
503 Service Unavailable
Retry-After: 1
{"error": {"code": "overloaded", "message": "server is busy"}}
```

v1 used a fixed limit of 500 requests (`ADMISSION_QUEUE_SIZE`), far above what one worker can finish in time.

This prevents unlimited request accumulation during overload.

The current implementation behaves as a bound on concurrently admitted requests rather than a separate waiting queue.

---

# Observability

InferEdge exposes Prometheus metrics from both the Go gateway and Python worker.

## Gateway Metrics

```text
http_requests_total{route,status}
http_request_duration_seconds
cache_hits_total
cache_misses_total
admission_rejected_total
async_jobs_queued_total
```

## Worker Metrics

```text
inference_requests_total
inference_duration_seconds
inference_batch_size
inference_batch_wait_seconds
inference_queue_depth
```

Prometheus runs inside the Kubernetes cluster and scrapes:

```text
gateway:8080/metrics
worker:8000/metrics
```

The batching metrics make it possible to correlate HTTP performance with actual batch formation.

---

# Kubernetes Deployment

InferEdge is containerized and deployed on Kubernetes.

The cluster currently contains:

```text
gateway
worker
redis
prometheus
```

The gateway and worker are exposed internally using Kubernetes `ClusterIP` Services.

External traffic enters through the NGINX Ingress Controller:

```text
inferedge.local
       │
       ▼
NGINX Ingress
       │
       ▼
Gateway Service
       │
       ▼
Gateway Pod
       │
       ▼
Worker Service
       │
       ▼
Worker Pod
```

The worker uses Kubernetes environment configuration for:

```text
WORKER_URL
REDIS_URL
CACHE_ENABLED
BATCHING_ENABLED
MAX_BATCH_SIZE
MAX_WAIT_MS
INTERACTIVE_CAPACITY_RPS
ADMISSION_LATENCY_TARGET_MS
```

Readiness and liveness probes are configured for the gateway, worker, and Redis.

---

# Benchmarking

InferEdge includes an automated Python benchmark that generates controlled open-loop traffic against the Kubernetes deployment.

Run:

```bash
python bench/benchmark.py
```

The benchmark automatically:

1. Disables dynamic batching
2. Restarts the Kubernetes worker
3. Runs ONNX inference at 10, 50, and 100 requests/second
4. Enables dynamic batching
5. Restarts the worker
6. Repeats the same workloads
7. Runs a cache-heavy workload
8. Queries Prometheus for batching metrics
9. Restores batching
10. Generates CSV and text summaries

Results are written to:

```text
bench/reports/<date>-<commit>/results.csv   (plus summary.txt and machine.txt)
```

---

# Benchmark Results

The benchmark compares ONNX inference with and without dynamic batching.

| Offered Load | No-Batching Throughput | Batching Throughput | Throughput Change | No-Batching p95 | Batching p95 | p95 Change | Avg Batch Size |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 RPS | 10.04 RPS | 10.03 RPS | -0.12% | 36.69 ms | 50.04 ms | +36.40% | 1.04 |
| 50 RPS | 24.20 RPS | 38.76 RPS | **+60.18%** | 9009.12 ms | 6034.98 ms | **-33.01%** | 11.88 |
| 100 RPS | 13.13 RPS | 20.36 RPS | **+55.04%** | 9228.34 ms | 9492.48 ms | +2.86% | 15.25 |

These measurements were collected from the local single-node Docker Desktop Kubernetes deployment and should be interpreted as a controlled comparison of configurations rather than general hardware-independent capacity numbers.

---

## Result Analysis

### 10 RPS: batching hurts latency

At low load, the average batch contained only:

```text
1.04 requests
```

There was therefore almost no opportunity to amortize inference across requests.

Throughput remained essentially unchanged:

```text
10.04 → 10.03 RPS
```

while p95 latency increased:

```text
36.69 ms → 50.04 ms
```

or approximately:

```text
+36.40%
```

At low traffic, the batching window therefore introduces additional waiting without producing meaningful batching.

---

### 50 RPS: batching becomes effective

At 50 offered RPS, average batch size increased to:

```text
11.88
```

Achieved throughput increased from:

```text
24.20 → 38.76 RPS
```

representing a:

```text
+60.18%
```

improvement in this benchmark.

At the same time, p95 latency under overload decreased from:

```text
9009.12 ms → 6034.98 ms
```

or:

```text
-33.01%
```

This is the clearest point in the experiment where batching provides a substantial benefit.

---

### 100 RPS: severe saturation

At 100 offered RPS, average batch size reached:

```text
15.25 / 16
```

meaning the batcher was operating close to its configured maximum.

Batching improved achieved throughput:

```text
13.13 → 20.36 RPS
```

or:

```text
+55.04%
```

but p95 latency remained approximately 9 seconds.

Both configurations were therefore operating under severe overload.

The fact that achieved throughput at 100 offered RPS was lower than at 50 offered RPS also indicates saturation, timeout/backlog effects, or benchmark-client effects. Therefore these measurements should not be interpreted as a precise determination of the system's maximum sustainable capacity.

---

# Cache Benchmark

The cache workload intentionally uses approximately:

```text
70% repeated inputs
30% unique inputs
```

Measured results:

| Metric | Result |
|---|---:|
| Cache hit rate | **68.60%** |
| p50 latency | **3.29 ms** |
| p95 latency | **90.58 ms** |
| Achieved throughput | **49.98 RPS** |

The measured 68.6% cache-hit rate closely follows the workload's intended repeated-input distribution.

Because exact cache hits are handled by the gateway, they avoid ONNX inference entirely.

---

# Key Findings

The experiments demonstrate that the usefulness of dynamic batching depends strongly on traffic intensity.

At low traffic:

```text
small batches
→ batching wait dominates
→ higher latency
→ negligible throughput improvement
```

At higher traffic:

```text
larger batches
→ inference work is amortized
→ higher achieved throughput
→ batching becomes worthwhile
```

The strongest observed result occurred at **50 offered RPS**, where dynamic batching increased achieved throughput by approximately **60%** while reducing p95 latency under overload by approximately **33%**.

At 100 offered RPS, batching continued to improve throughput, but both configurations showed severe saturation.

The experiment therefore supports the project's central hypothesis:

> **Dynamic batching is a workload-dependent optimization rather than a universally beneficial one.**

---

# Project Structure

```text
inferedge/
├── gateway/
│   ├── main.go
│   ├── handlers.go
│   ├── cache.go
│   ├── admission.go
│   ├── jobs.go
│   ├── metrics.go
│   ├── go.mod
│   └── Dockerfile
│
├── worker/
│   ├── main.py
│   ├── model.py
│   ├── batcher.py
│   ├── jobs.py
│   ├── metrics.py
│   ├── requirements.txt
│   └── Dockerfile
│
├── model/
│   ├── baseline_pytorch.py
│   ├── export_onnx.py
│   ├── test_onnx.py
│   ├── verify_parity.py
│   ├── minilm.onnx
│   └── minilm.onnx.data
│
├── bench/
│   ├── benchmark.py
│   └── reports/            # one folder per run: results, summary, machine.txt
│
├── deploy/
│   └── k8s/
│       ├── namespace.yml
│       ├── configmap.yaml
│       ├── gateway.yaml
│       ├── worker.yaml
│       ├── redis.yaml
│       ├── prometheus-config.yaml
│       ├── prometheus.yaml
│       └── ingress.yaml
│
├── prometheus/
│   └── prometheus.yml
│
├── docker-compose.yml
├── .env.example
└── README.md
```

---

# Local Development

The complete development stack can also be run using Docker Compose:

```bash
docker compose up -d --build
```

Services:

```text
Gateway      http://localhost:8080
Worker       http://localhost:8000
Prometheus   http://localhost:9090
Redis        localhost:6379
```

---

# Kubernetes

InferEdge has been validated on Docker Desktop Kubernetes using a single control-plane node.

Example cluster state:

```text
gateway      Running
worker       Running
redis        Running
prometheus   Running
```

The application is accessible through:

```text
http://inferedge.local
```

when the local hosts entry and NGINX Ingress Controller are configured.

---

# Configuration

Important environment variables:

| Variable | Default | Purpose |
|---|---:|---|
| `WORKER_URL` | `http://worker:8000` | Worker service endpoint |
| `REDIS_URL` | `redis://redis:6379` | Redis endpoint |
| `CACHE_ENABLED` | `true` | Enable exact-match caching |
| `BATCHING_ENABLED` | `true` | Enable dynamic batching |
| `MAX_BATCH_SIZE` | `16` | Maximum inference batch size |
| `MAX_WAIT_MS` | `10` | Maximum batching window |
| `INTERACTIVE_CAPACITY_RPS` | `99.9` | Sustainable throughput from `bench/sweep.py`; admission input |
| `ADMISSION_LATENCY_TARGET_MS` | `100` | Latency target; admission limit = capacity x target |
| `ADMISSION_LIMIT` | unset | Optional override of the computed limit |

---

# Design Decisions

### Why Go for the gateway?

The gateway handles HTTP traffic, admission control, caching, request routing, async job creation, and metrics. Go provides lightweight concurrency and is well suited to this systems-oriented portion of the platform.

### Why Python for the worker?

Python provides direct access to the Hugging Face and ONNX Runtime ecosystems while keeping ML-specific logic isolated from the gateway.

### Why ONNX Runtime?

ONNX separates model serving from the original PyTorch training/runtime environment and provides a lightweight CPU inference path for the worker.

### Why Redis?

Redis serves two distinct lightweight infrastructure requirements:

- exact-match inference caching
- asynchronous job queue/state management

### Why not a semantic cache?

A semantic cache would generally require computing an embedding before determining similarity. Since embedding generation is the expensive operation InferEdge is attempting to avoid on a cache hit, the current implementation deliberately uses exact normalized-text matching.

### Why Kubernetes?

Kubernetes provides service discovery, deployment management, health probes, configuration, networking, and a realistic orchestration environment for the gateway, worker, Redis, and Prometheus components.

---

# Current Scope

Implemented:

- Go API gateway
- Python FastAPI inference worker
- MiniLM embeddings
- PyTorch baseline
- ONNX model export
- PyTorch/ONNX parity validation
- ONNX Runtime CPU inference
- Dynamic batching
- Configurable batching on/off
- Redis exact-match caching
- Redis asynchronous jobs
- Bounded admission control
- Prometheus gateway metrics
- Prometheus worker/batching metrics
- Docker Compose development environment
- Kubernetes deployments and services
- Kubernetes health probes
- NGINX Ingress
- Automated open-loop benchmarking
- Cache workload benchmarking
- Benchmark result generation

InferEdge intentionally keeps several production concerns outside the current scope, including multi-node deployment, persistent Redis storage, TLS, authentication, autoscaling, and production-grade distributed job delivery semantics.

---

# Conclusion

InferEdge demonstrates the design and measurement of a containerized ML inference system rather than focusing solely on model execution.

The project combines:

**ML inference**
→ MiniLM + ONNX Runtime

**Systems engineering**
→ Go gateway + admission control + asynchronous processing

**Performance engineering**
→ dynamic batching + controlled load testing

**Caching**
→ Redis exact-match inference cache

**Observability**
→ Prometheus metrics

**Infrastructure**
→ Docker + Kubernetes + NGINX Ingress

Most importantly, the benchmark demonstrates why serving-system optimizations must be evaluated under realistic traffic conditions: **dynamic batching can hurt latency when traffic is sparse and substantially improve throughput when sufficient concurrent work exists to form useful batches.**