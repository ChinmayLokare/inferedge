# M0: Baseline and skeleton

> **One sentence:** we made v1 start cleanly from a fresh clone, measured it honestly, and added tests and CI, so that every later change can be compared against a real "before".

**Status:** ✅ Done (branch `m0-baseline`; baseline measured on commit `53214e6`)
**Reading time:** about 20 minutes. Every level ends with a ✅ check.

## 🧭 Levels

| Level | Idea | Difficulty |
|---|---|---|
| 1 | The big picture: what v1 is | 🟢 |
| 2 | One request's journey | 🟢 |
| 3 | Batching, and why it's a trade-off | 🟢 |
| 4 | The cache and background jobs | 🟡 |
| 5 | Making a fresh clone work | 🟡 |
| 6 | Measuring honestly | 🟠 |
| 7 | Tests and CI | 🟠 |
| 8 | Problems we hit and how we fixed them ⭐ | 🔴 |
| — | Interview questions and answers | 🎯 |

## The running example 🏃

Every milestone doc follows the same two things:

- **A request:** the sentence *"Pump pressure dropped below threshold"*, sent to the embedding API.
- **An incident:** someone raises the batching wait `MAX_WAIT_MS` from 10 to 500 in config. Autopilot (M4) should find and fix it.

| What | Value at M0 | Where it came from |
|---|---|---|
| Endpoint | `POST /v1/inference` (v1) | [gateway/main.go](../gateway/main.go) |
| Embedding length | 384 numbers | Docker Compose run, 2026-12-27 |
| Inference time, first call (cache miss) | 29 ms | same run (`inference_ms: 29.068`) |
| Second call | cache hit, worker not called | same run (`cache_hit: true`) |
| ONNX vs PyTorch for this sentence | cosine similarity 1.00000004 | `make model` output, 2026-12-27 |
| The incident | not possible to detect yet: v1 has no alerts | — |

## Level 1 of 8: The big picture 🟢

**🎯 Goal:** know the five parts of v1 and what each one does.

```mermaid
flowchart LR
    C[Client] --> I[NGINX Ingress]
    I --> G[Go gateway]
    G -->|cache, job state| R[(Redis)]
    G -->|HTTP /infer| W[Python worker]
    R -->|job queue| W
    W --> M[MiniLM on ONNX Runtime]
    P[Prometheus] -.scrapes.-> G
    P -.scrapes.-> W
```

| Part | Plain words | Where |
|---|---|---|
| Gateway | The front door: checks the request, looks in the cache, limits how many requests are inside at once, asks the worker | [gateway/](../gateway/) |
| Worker | The kitchen: turns text into 384 numbers (an *embedding*) with the MiniLM model | [worker/](../worker/) |
| Redis | A fast shared notebook: the cache and the background job list | `deploy/k8s/redis.yaml` (removed after M2; now [charts/inferedge](../charts/inferedge/)) |
| Prometheus | Collects counters and timings from both services | `deploy/k8s/prometheus.yaml` (removed after M2) |
| Kubernetes | Runs all of the above on the laptop (Docker Desktop) | `deploy/k8s/` (removed after M2; now the Helm chart [charts/inferedge](../charts/inferedge/)) |

**Why two languages?** Go is good at handling many network connections cheaply. Python is where the ML libraries are.

✅ **Check yourself:** which part would you change to make cache lookups smarter? *(The gateway: it owns the cache.)*

## Level 2 of 8: One request's journey 🟢

**🎯 Goal:** follow our sentence from the client to the answer.

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant W as Worker
    C->>G: {"text": "Pump pressure dropped below threshold"}
    G->>G: room inside? (500 slots)
    G->>R: cache:{sha256 of the cleaned-up text}?
    alt cached
        R-->>G: embedding
    else not cached
        G->>W: POST /infer
        W-->>G: embedding (29 ms of inference)
        G->>R: save it for 1 hour
    end
    G-->>C: 384 numbers
```

| Step | Plain words | Where |
|---|---|---|
| Admission | If 500 requests are already inside, say "busy" (`503`) right away | [gateway/admission.go](../gateway/admission.go) |
| Cache key | Trim, lowercase, squash spaces, then hash | [gateway/cache.go](../gateway/cache.go) |
| Worker call | HTTP with a 10 s timeout | [gateway/handlers.go](../gateway/handlers.go) |

✅ **Check yourself:** would "PUMP pressure  dropped below threshold" hit the cache after our sentence? *(Yes. Lowercasing and squashing spaces give the same key.)*

## Level 3 of 8: Batching, and why it's a trade-off 🟢

**🎯 Goal:** understand why waiting a little can make things faster, and when it can't.

*Dynamic batching* means the worker collects requests for up to 10 ms, or until it has 16, then runs the model once for all of them. One model run for 14 texts is much cheaper than 14 separate runs.

- **At light load (10 RPS),** nobody else arrives in those 10 ms. Batches average 1.04 items, so the wait buys nothing.
- **At 50 RPS,** batches average about 14 items, and in the good runs the worker kept up much better (see Level 6 for why "good runs" matters).

Where: [worker/batcher.py](../worker/batcher.py), `DynamicBatcher._batch_loop`.

✅ **Check yourself:** why can't batching help at 10 RPS? *(Requests arrive about 100 ms apart, so a 10 ms window almost never catches a second one.)*

## Level 4 of 8: The cache and background jobs 🟡

**🎯 Goal:** know the two jobs Redis does.

| Use | Key | How it works |
|---|---|---|
| Cache | `cache:{hash}` | Embedding stored as JSON for 1 hour |
| Job state | `job:{id}` | A hash: `queued` → `running` → `completed` or `failed` |
| Job queue | `jobs:queue` | The gateway pushes to the list; the worker pops with `BLPOP` |

There are two weak spots, and M1 fixes both:
- **A worker crash loses the job.** `BLPOP` removes the job before it's done, with no acknowledgement.
- **Jobs skip the batcher.** They call the model directly, so they compete with live traffic. A test documents this: [worker/tests/test_jobs.py](../worker/tests/test_jobs.py).

✅ **Check yourself:** what does a client see if the worker crashes in the middle of a job? *(`running` until the key expires an hour later.)*

## Level 5 of 8: Making a fresh clone work 🟡

**🎯 Goal:** anyone can clone the repo and get v1 running.

I cloned the repo into an empty folder and followed the steps a newcomer would. Five things broke (Problems 1–4 below, plus Kubernetes being switched off in Docker Desktop). The fixes:

| Fix | Where |
|---|---|
| Pinned tool versions, including the missing `onnxscript` | [model/requirements.txt](../model/requirements.txt) |
| A parity gate that fails (exit 1) when ONNX drifts from PyTorch | [model/verify_parity.py](../model/verify_parity.py), [model/parity.toml](../model/parity.toml) |
| Defaults for every Compose variable and configurable host ports | [docker-compose.yml](../docker-compose.yml) |
| Pinned worker libraries and image tags | [worker/requirements.txt](../worker/requirements.txt) |
| One command per task | [Makefile](../Makefile) (`make model`, `make up`, `make deploy`, …) |

✅ **Check yourself:** why pin versions when the latest ones work today? *(So the same commit builds the same thing next month. Unpinned dependencies are why the export broke in the first place.)*

## Level 6 of 8: Measuring honestly 🟠

**🎯 Goal:** get "before" numbers that M1 can be fairly compared against.

The benchmark sends requests at a fixed rate ("open loop"), whether or not earlier ones have finished. That's how real traffic behaves. I made three changes before trusting it:

1. **Count failures.** v1's p95 covered successful requests only. We now report the error rate and a p95 that includes failures.
2. **Let the worker drain between runs.** Otherwise a run inherits the previous run's backlog.
3. **Repeat runs.** Three per setting, reported as a median with a min-to-max range.

The v1 baseline ([bench/reports/baseline-v1.md](../bench/reports/baseline-v1.md)) gives a median with a [min to max] range:

| Load | Setup | p95, successes | Requests failed | Achieved RPS |
|---|---|---|---|---|
| 10 | batching | 97 ms | 0% | 10.0 |
| 50 | no batching | 9457 ms | 53% | 18.9 |
| 50 | batching | 9228 ms | 45% [9% to 76%] | 18.3 [8.1 to 30.2] |
| 100 | batching | 9566 ms | 78% | 14.7 |

**What it means:** under overload, v1 doesn't slow down gracefully. Requests wait about 10 s and then fail. The machine was an i5-9300HF laptop; the full details are in each run's `machine.txt`.

✅ **Check yourself:** if M1 gets one run at 50 RPS with 30 RPS achieved, is that an improvement? *(Not proven. 30.2 is inside the baseline range. It needs 3 runs whose range clears the baseline.)*

## Level 7 of 8: Tests and CI 🟠

**🎯 Goal:** one command says whether the code is healthy, and GitHub runs it on every push.

| Check | Tool | What it covers |
|---|---|---|
| Go format, vet, lint | `gofmt`, `go vet`, golangci-lint | Style and common bugs |
| Go tests | `go test` (33 passing) | Cache keys, admission, handlers with a fake worker; Redis tests that skip when Redis is down |
| Python lint, format | Ruff | Style, imports, common bugs |
| Python types | Pyright | Type mistakes |
| Python tests | pytest (18 passing) | The batcher with a fake model, HTTP endpoints, jobs with an in-memory Redis |

Run everything with `make check`; CI runs the same checks: [.github/workflows/ci.yml](../.github/workflows/ci.yml). No test loads the real model or calls an LLM.

✅ **Check yourself:** why use a fake model in the batcher tests? *(They test the batching logic, not MiniLM. A fake model is instant, needs no 90 MB file, and records exactly which batches it received.)*

## Level 8 of 8: Problems we hit and how we fixed them ⭐ 🔴

### Problem 1: The model export crashed on a fresh clone 📦
- **Symptom:** `python model/export_onnx.py` failed with `ModuleNotFoundError: No module named 'onnxscript'`.
- **Cause:** the model scripts had no requirements file. PyTorch 2.16's ONNX export imports `onnxscript`, which doesn't come with PyTorch.
- **Fix:** a pinned [model/requirements.txt](../model/requirements.txt), installed by `make dev`.
- **Result:** export works and the parity check passes with a max absolute difference of 0.00000016 (2026-12-27, torch 2.16.0+cpu, onnxruntime 1.32.0).

### Problem 2: The parity check couldn't fail ✅
- **Symptom:** `verify_parity.py` printed differences but always exited 0.
- **Cause:** no threshold.
- **Fix:** thresholds in [model/parity.toml](../model/parity.toml); the script exits 1 on failure.
- **Result:** tested both ways. An impossible threshold gives `PARITY FAILED` with exit 1; the real one gives `PARITY PASSED` with exit 0.

### Problem 3: Docker Compose started with blank settings ⚙️
- **Symptom:** without a `.env` file, `docker compose config` warned that every variable was blank.
- **Cause:** `${VAR}` with no defaults. The worker would crash on `int("")`.
- **Fix:** `${VAR:-default}` for every variable, and configurable host ports ([docker-compose.yml](../docker-compose.yml)). Port 8080 is taken on the dev laptop, so `.env` sets `GATEWAY_PORT=18080`.

### Problem 4: The worker needs the internet to start 🌐 (fixed in M1 step 2)
- **Symptom:** every worker start downloads the tokenizer from Hugging Face.
- **Cause:** `AutoTokenizer.from_pretrained` at startup ([worker/model.py](../worker/model.py)).
- **Fix (M1 step 2):** the tokenizer is saved by `make model` and baked into the image, with a model registry that pins the revision and checks file checksums. The worker now starts with `docker run --network none` ([M1 doc](M1-fix-and-measure.md)).

### Problem 5: The v1 p95 numbers hid failures 📉
- **Symptom:** v1 reported p95 ≈ 9 s at 50 and 100 RPS and looked merely slow.
- **Cause:** percentiles covered successful requests only. In the v1 CSV, 358 of 1000, 1607 of 2000 and 1390 of 2000 requests had failed. The gateway's 10 s timeout caps how slow a "success" can be.
- **Fix:** the benchmark now reports `error_rate`, `failures_by_kind` (for example `502:572`) and `p95_all_ms` ([bench/benchmark.py](../bench/benchmark.py)).
- **Result:** the baseline shows 45–81% median failure rates under overload, and `503` admission rejections at 100 RPS that v1 never reported.

### Problem 6: Two identical runs disagreed by 2.6x 🎲
- **Symptom:** same commit, minutes apart. At 50 RPS with batching, p95 was 3106 ms in one run and 8046 ms in the other.
- **Cause:** 50 RPS is just above what one worker handles, so small capacity changes decide how long the queue grows.
- **Fix:** 3 runs per setting, combined by [bench/aggregate.py](../bench/aggregate.py).

### Problem 7: The cache test inherited the overload before it 🧹
- **Symptom:** the cache workload had p95 of 6–7 s and a hit rate of only 50%.
- **Cause:** it ran straight after the 100 RPS overload, behind the worker's leftover backlog.
- **Fix:** `wait_until_drained()` probes until 3 fresh requests in a row answer in under 200 ms ([bench/benchmark.py](../bench/benchmark.py)).
- **Result:** 68.6% hit rate and 4 ms p50 in all 3 baseline runs; draining took up to 7.2 s.

### Problem 8: A one-off stall at 10 RPS 🥶 (open)
- **Symptom:** one run gave p50 of 21 ms but p95 of 2686 ms with no batching at 10 RPS.
- **Cause:** unknown (first run after a worker restart).
- **Result:** in 4 later runs, p95 stayed between 57 and 100 ms.

### Problem 9: Batching at 50 RPS sometimes collapses 💥 (fixed in M1)
- **Symptom:** across 5 runs it delivered 43.5, 35.7, 8.1, 18.3 and 30.2 RPS, with 0% to 75.5% errors.
- **Cause (hypothesis):** when waits reach the gateway's 10 s timeout, the worker keeps computing answers nobody is waiting for, because v1 has no deadlines or cancellation. Useful throughput collapses.
- **Fix:** M1's deadlines, dropping expired work, and admission sized by Little's law.
- **Result (M1):** the hypothesis held. Deadlines alone made it worse (M1 Problem 12); with admission, 50 RPS with batching gave 30.8 [30.1 to 32.3] successful requests per second with a p95 of 175 ms in 3 runs on Docker Compose. See the M1 gate in [M1-fix-and-measure.md](M1-fix-and-measure.md).

### Problem 10: Every file looked unformatted 🪟
- **Symptom:** `gofmt -l` listed every Go file.
- **Cause:** Windows had checked the files out with CRLF line endings; the repo stores LF.
- **Fix:** [.gitattributes](../.gitattributes) with `eol=lf`, then CRs stripped from the working copy. No file content changed.

## 🗂️ Every file this milestone added or changed

| File | What it does |
|---|---|
| [CLAUDE.md](../CLAUDE.md), [docs/design.md](../docs/design.md) | Rulebook and design, checked against the code |
| [docs/code-map.md](../docs/code-map.md) | Diagrams of how the code connects |
| [docker-compose.yml](../docker-compose.yml), [.env.example](../.env.example) | Defaults and configurable ports |
| [model/requirements.txt](../model/requirements.txt), [model/parity.toml](../model/parity.toml), [model/verify_parity.py](../model/verify_parity.py) | Reproducible export and a real parity gate |
| [worker/requirements.txt](../worker/requirements.txt), [worker/requirements-dev.txt](../worker/requirements-dev.txt) | Pinned runtime and test dependencies |
| [bench/benchmark.py](../bench/benchmark.py), [bench/aggregate.py](../bench/aggregate.py), [bench/requirements.txt](../bench/requirements.txt) | Honest benchmark, repeat-run summary |
| [bench/reports/](../bench/reports/) | v1 historical results, 5 M0 runs, `baseline-v1.md` |
| [gateway/*_test.go](../gateway/) | Go tests |
| [worker/tests/](../worker/tests/) | Python tests |
| [Makefile](../Makefile), [pyproject.toml](../pyproject.toml), [.golangci.yml](../.golangci.yml), [.github/workflows/ci.yml](../.github/workflows/ci.yml) | Commands, lint config, CI |
| [.gitattributes](../.gitattributes) | LF line endings |
| `deploy/k8s/redis.yaml` (removed after M2; now [charts/inferedge](../charts/inferedge/)), `deploy/k8s/prometheus.yaml` (removed after M2) | Pinned image tags |
| Go and Python source | Formatting and import sorting only, plus one checked `Close()` error |

## 🎯 Interview questions and answers

**Q:** Why measure before changing anything?
**A:** Without a "before", any "after" number is just a number. I also found that the original benchmark hid failures, so the old numbers would have made M1 look better or worse for the wrong reasons. Now every comparison is against the same harness on the same machine.

**Q:** Your v1 README said batching improved throughput by 60% at 50 RPS. Is that true?
**A:** It happened in one run, but it isn't reliable. Across 5 runs, batching at 50 RPS ranged from 8.1 to 43.5 RPS achieved. The system sits on a knife-edge at that load: if waits reach the 10 s timeout, the worker wastes effort on abandoned requests and throughput collapses. So I report a median and range over 3 runs, and M1 fixes the cause instead of the number.

**Q:** Why count failed requests in latency at all?
**A:** A system that fails 80% of requests after 10 s can still show a "good" p95 if you only look at successes. Reporting the error rate next to p95, plus a p95 over all requests, makes overload visible. The trade-off: a p95 that includes failures pins at the timeout, so it shows that overload happened, not how much.

**Q:** How do your tests avoid depending on the model or Redis?
**A:** The batcher and HTTP tests use a fake model that returns predictable vectors and records the batches it saw. Job tests use an in-memory Redis. The Go tests use a fake worker server. Real-Redis tests exist too, but they skip when Redis isn't running; CI runs them with a Redis service.

**Q:** What's still wrong with v1 after M0?
**A:** All of design doc section 5. The biggest items: no deadlines (the worker computes answers nobody is waiting for), a job queue that loses jobs on a crash, and a cache key with no model version. M0 only made the system reproducible and measurable.

## 📝 Q&A log (added when you ask about this milestone)

*(empty so far)*
