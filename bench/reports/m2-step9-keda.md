# M2 step 9: KEDA autoscaling and batch dilution

Branch `m2-keda`, measured 2026-12-31 on the local k3d cluster (k3s v1.35.5,
one node; the WSL VM is capped at 3 GB; host 7.9 GB). llama.cpp, Jaeger and
the reranker were switched off for these runs to fit four workers in memory;
only embeddings were measured.

## What had to change before scaling could help

Three things assumed exactly one worker. Each would have made extra pods
useless or invisible:

| Part | One-worker assumption | Fix |
|---|---|---|
| Gateway gRPC client | one HTTP/2 connection through the `worker` Service, so every call goes to one pod | dial `dns:///worker-headless:50051` with `round_robin`; the worker closes connections after `GRPC_MAX_CONNECTION_AGE_MS` (30 s) so the gateway re-resolves and finds new pods |
| Gateway admission | interactive limit fixed at 10 texts (one worker's Little's-law limit) | limit = 10 x ready workers, from a DNS lookup of the headless service every `WORKER_REFRESH_MS` (5 s); `inferedge_workers_ready` |
| Prometheus | static target `worker:8000` scrapes one random pod per scrape | `dns_sd_configs` on the headless service: every pod is a target |

Tests: `TestGRPCRoundRobinSpreadsCalls` (two fake workers behind one name;
fails with 20 calls and 0 when `round_robin` is removed),
`TestWorkerCountScalesInteractiveLimit`, `test_server_options_set_connection_age`.

## Batch dilution at 1, 2 and 4 replicas

`bench/dilution.py`, replicas fixed through Helm (`worker.replicas`), open-loop
load through Traefik for 20 s per row, 3 runs. Median [min to max]:

| Replicas | Offered RPS | Successful/s | p95 ms | Errors | Avg batch | Largest pod share |
|---|---|---|---|---|---|---|
| 1 | 50 | 47.1 [43.0 to 49.8] | 268 [51 to 277] | 5.8% [0.5 to 14.1] | 1.15 [1.05 to 1.21] | 100% |
| 1 | 100 | 96.2 [91.4 to 96.5] | 113 [105 to 141] | 3.6% [3.4 to 8.5] | 2.74 [2.72 to 2.81] | 100% |
| 2 | 50 | 50.0 [49.9 to 50.0] | 46 [42 to 79] | 0% [0 to 0] | 1.01 [1.01 to 1.02] | 50% |
| 2 | 100 | 99.9 [94.9 to 100.0] | 131 [96 to 183] | 0% [0 to 4.9] | 1.18 [1.11 to 1.26] | 50% |
| 4 | 50 | 50.0 [48.4 to 50.0] | 44 [35 to 67] | 0% [0 to 3.3] | 1.00 [1.00 to 1.05] | 25% |
| 4 | 100 | 90.1 [69.4 to 100.0] | 87 [64 to 465] | 9.9% [0 to 29.6] | 1.05 [1.01 to 2.26] | 25% |

Runs: [r1](2026-12-31-afb761d-dirty-dilution-r1/summary.txt),
[r2](2026-12-31-afb761d-dirty-dilution-r2/summary.txt),
[r3](2026-12-31-afb761d-dirty-dilution-r3/summary.txt). The `-dirty` suffix is
the uncommitted step 9 code, committed as `m2-keda` right after.

**What holds in all 3 runs**
- Round-robin splits the texts exactly evenly: 50% each with 2 pods, 25% with 4.
- Batches dilute as the design predicted: at 100 RPS the average batch falls
  from 2.74 texts with one worker to 1.18 with two and about 1.0 with four.
  With `MAX_WAIT_MS=0` (ADR-0011) a worker only batches what queued while it
  was busy, and a less busy worker has less queued.
- Going from 1 to 2 workers removes the rejections at 100 RPS (median 3.6% to
  0%) and at 50 RPS.

**What this laptop can't show**
- Four workers don't fit: run 2 ended with 167 MB free and run 3 started with
  22 MB and about 17,000 pages/s. The 4-replica 100 RPS row (up to 29.6%
  errors) is the machine paging, not the platform. The design's risk row
  ("development machine too small to show scaling") applies.
- Throughput above 100 RPS wasn't offered, so these runs show headroom, not a
  higher ceiling.
- The 1-replica 50 RPS row is noisy (0.5% to 14.1% errors, p95 51 to 277 ms):
  50 RPS is half of one worker's capacity, yet the admission gate rejected
  bursts. Not explained yet.

## The scaling signal: offered load, not queue depth

The design said to scale on interactive queue depth. Measured with one worker
first (k3d, same day): the average queue depth was 0.25 at 50 RPS and only 1.0
at 100 RPS (one worker's capacity), with a peak of 3. Admission keeps the queue
short on purpose, so a threshold of 4 would never fire, and a threshold near 1
would flap: adding a worker empties the queue, the signal drops, and KEDA
removes the worker again.

Instead KEDA scales on offered load, which doesn't change when workers are
added: `sum(rate(inferedge_offered_texts_total{lane="interactive"}[30s]))`, a
new gateway counter of every text that asks for admission (admitted or
rejected; cache hits excluded), with 70 texts/s per worker (70% of the measured
99.9 RPS). Jobs use the redis-streams `lagCount` trigger (entries not yet
delivered to any worker; Redis 7+), 20 per worker. Scale-down waits 60 s.

## KEDA demo

`bench/scale_demo.py` ([run](2026-12-31-afb761d-dirty-keda-r1/summary.txt),
samples every 5 s in `samples.csv`). KEDA 2.21.2 (`make keda`), webhooks off.

| Phase | What happened |
|---|---|
| idle 30 s | 1 replica |
| 100 RPS for 120 s | offered rate reached 84 texts/s at about 30 s in; KEDA set 2 replicas; the second worker was ready and counted by the gateway about 16 s later |
| idle 150 s | back to 1 replica about 60 s after the load stopped (the stabilization window) |
| 300 jobs x 16 texts | lag trigger set 4 replicas within one sample; backlog cleared, workers stayed at 4 for the window |

Result: replicas followed the load (exit 0). The interactive phase had 26.4%
errors, mostly while one worker carried 100 RPS before the second was ready;
the run also started with 262 MB free and heavy paging, so that number is not a
benchmark result.

## Serving benchmark

Step 9 changes the request path (round_robin, connection age, admission). On
Compose there is one worker and `WORKER_REPLICAS_DNS` is unset, so the limit
stays 10 and round_robin has one address. The before-and-after Compose run
(step 8 against step 9) is part of the step 12 runs; steps 10 and 11 change no
serving code, so that comparison isolates step 9.
