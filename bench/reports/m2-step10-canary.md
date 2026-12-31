# M2 step 10: worker canary with Argo Rollouts, synced by Argo CD

Branch `m2-canary`, 2026-12-31, local k3d cluster (one node, WSL VM capped at
3 GB). Argo CD v3.6.7 in core mode (no UI, no SSO) and Argo Rollouts v1.11.0,
both pinned (`make argo`). The cluster follows `charts/inferedge` with
`values-k3d.yaml` from the `m2-canary` branch on GitHub
([deploy/argo/inferedge-app.yaml](../../deploy/argo/inferedge-app.yaml)),
so every change below reached the cluster as a git commit.

## How the canary works

- The worker is an Argo Rollouts `Rollout` (`rollouts.enabled`): 10%, 90 s
  pause, 50%, 90 s pause, 100%. KEDA scales the Rollout.
- **No traffic router.** The gateway's gRPC `round_robin` gives every pod an
  equal share, so a step's weight becomes canary pods over all pods. With one
  stable pod, both 10% and 50% mean one canary pod, about half of the calls.
  Real 10% steps need about ten pods or a traffic router.
- **Analysis on the canary pods only.** Prometheus now finds workers through
  Kubernetes pod discovery (a read-only Role), so worker metrics carry
  `rollouts_pod_template_hash`. Three checks every 20 s after a 60 s start
  delay (pod start plus the gateway's 30 s gRPC connection age), any failure
  aborts:

| Check | Query (canary pods) | Pass |
|---|---|---|
| canary-traffic | requests + deadline drops per second | >= 1 |
| deadline-drop-ratio | deadline drops / (requests + drops) | <= 5% |
| queue-wait-p95 | p95 of `inferedge_queue_wait_seconds` (interactive) | <= 100 ms (the admission budget) |

  The traffic check exists because "no data" counts as 0 in the other two: a
  canary that gets no calls would otherwise pass.
- **Per-version settings.** `worker.env` overrides the shared ConfigMap in the
  pod template only, so a canary can carry a setting the stable pods don't.

## Results

`bench/canary_demo.py` sends a steady 30 RPS through Traefik and samples the
Rollout every 5 s until the canary is promoted or rolled back.

| Change (commit) | Outcome | Canary measurements | Run |
|---|---|---|---|
| harmless: `WORKER_RELEASE` env (`abc868d`) | **promoted** after both pauses, 200 s | p95 queue wait 18 to 24 ms, drop ratio 0, about 14 req/s | [canary-good](2026-12-31-de0b295-canary-good-r1/summary.txt) |
| the running-example incident: `MAX_WAIT_MS=500` (`0d2c981`) | **rolled back** 61 s after the canary started, at the first measurement | p95 queue wait 476 ms, drop ratio 23.6%, 7.1 req/s | [canary-bad](2026-12-31-abc868d-canary-bad-r1/summary.txt) |

After the rollback the Rollout stays `Degraded` (git still asks for the bad
version) while the stable pods keep serving. Reverting the commit (`5247b7d`)
made git match the running pods again: Rollout `Healthy`, Argo CD `Synced`,
no pod restarted.

**Load during the demos is not a benchmark.** The steady load saw 9.6% errors
during the good canary (488 admission rejections, about 135 deadline drops)
and 27.3% during the bad one (about half the calls went to the bad canary
before the rollback). Host memory was 114 to 263 MB free with 4,000 to
11,000 pages/s throughout: Argo CD and Rollouts added about 700 MB inside the
VM (2.36 of 2.98 GB used).

## Problems hit

- Two Argo Rollouts CRDs are too large for client-side `kubectl apply` (the
  last-applied annotation passes 256 KiB); `--server-side` works.
- Argo CD core mode doesn't create the `default` project (the API server
  normally does). Added `deploy/argo/project.yaml`, limited to this repository
  and the `inferedge` namespace.
- Helm 4's `--wait` can't tell when an Argo Rollout is ready: switching the
  worker to a Rollout with `helm upgrade --wait` applied everything but timed
  out and marked the release failed. Argo CD manages the release from here.
- With Argo CD self-heal on, a `helm upgrade` or a ConfigMap edit is put back
  to git. `bench/dilution.py` and `make bench` (which toggles
  `BATCHING_ENABLED`) need the Application removed first; benchmarks run on
  Compose anyway (ADR-0010).
