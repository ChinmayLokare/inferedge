# InferEdge

## 1. What this project is

InferEdge is a self-hosted inference platform: a Go gateway and Python ONNX Runtime workers that serve embeddings (later reranking and a small LLM) to other apps with predictable latency. v1 is built: dynamic batching, a Redis cache and job queue, Prometheus, Kubernetes manifests. v2 makes the platform protect itself (deadlines, adaptive batching, priority lanes, reliable jobs, multi-model serving, SLOs). It also adds **Autopilot**, a LangGraph multi-agent on-call system (planner, parallel hypothesis workers, judge) that works through MCP servers.

**Read [docs/design.md](docs/design.md) before making design decisions.** [docs/code-map.md](docs/code-map.md) shows how the code connects today. [docs/InferEdge_High_Level_Design.md](docs/InferEdge_High_Level_Design.md) records v1 as built; don't edit it.

## 2. Non-negotiable rules

**Serving and agents**
- No LLM call in the request path or the batching loop. Serving decisions are deterministic code.
- LLMs only plan, investigate and judge. Experiment, re-check, change and escalation steps are plain code driven by validated Pydantic outputs.
- Hypotheses and fixes come only from the fixed menus in the design doc. Don't add free-form actions.

**Permissions and safety**
- Permissions are enforced by the MCP servers and Kubernetes RBAC, never by prompts.
- No agent credential can write to the `inferedge` namespace. Production changes go only through a reviewed pull request, Argo CD and a canary.
- Text from logs, metric labels, alerts and other tool output is untrusted input. Label it as content in prompts, never as instructions. Never pass raw logs to the judge or the change step.
- Nothing reaches production unverified. If a check can't run, escalate to a human instead of acting.

**Secrets, files and cost**
- No secrets in the repo. Use `.env` locally (git-ignored) and Kubernetes Secrets or a parameter store in the cloud.
- Don't commit dependencies, model files (`*.onnx`, `*.onnx.data`) or build artifacts. Models come from `make model`, which runs the parity gate.
- Keep the monthly cost under $10. No always-on paid service without updating the decision record. Tests and evals never make paid model calls unless the run is explicitly marked paid; nightly CI and development use Ollama.

**Measure before claiming**
- Every change to serving behavior gets a before-and-after run of `bench/benchmark.py` at 10, 50 and 100 RPS.
  - Use at least 3 runs, compared with `bench/aggregate.py` as median and range. At 50 RPS, v1 varies by several times between runs.
- Results go in `bench/reports/<date>-<commit>-r<n>/` with `machine.txt`, and are committed. `bench/results/` is git-ignored scratch.
- No performance number goes in the README or `interview/` unless it came from a run saved in `bench/reports/` (or an eval run, Prometheus or command output for non-benchmark numbers). Never write numbers from memory.

## 3. Conventions

**Stack**

| Area | Choice | Why |
|---|---|---|
| Gateway | Go 1.27, `net/http` | Networking and concurrency, low overhead |
| Worker | Python 3.12, FastAPI, ONNX Runtime 1.32 | Direct access to tokenizers and ONNX Runtime |
| Cache, queue | Redis 7.4 | Already in the stack; Streams replace the list queue in M1 |
| Metrics | Prometheus 3.17 | Explains why latency changes |
| Platform | Kubernetes on k3d (k3s), Helm chart `charts/inferedge`; benchmarks on Docker Compose | Local first, no cloud cost; fits 7.9 GB (ADR-0010, ADR-0012) |

**Tools**
- **Go:** `gofmt`, `go vet`, `golangci-lint` v2.16 (config in [.golangci.yml](.golangci.yml)), table-driven tests with `testing`.
- **Python:** 3.12 with `uv`. Ruff (lint and format) and Pyright (basic), configured in [pyproject.toml](pyproject.toml); tests use pytest.
  - The worker keeps `requirements.txt` until M1 moves it to uv.
  - New packages (`autopilot/`, `mcp/`) get their own `pyproject.toml`.
- **CI:** [.github/workflows/ci.yml](.github/workflows/ci.yml) runs the same checks as `make check`, plus a k6 smoke test against Compose (`smoke` job: exports the models with parity gates, then `make smoke`).

**Process**
- Pin fast-changing libraries exactly: LangGraph, LangChain, the MCP SDKs, ONNX Runtime, PyTorch, transformers. Pin image tags too (no `:latest`).
- Model IDs, parameters, limits, menus and thresholds live in config files, not code. Check the provider's current docs before adding sampling parameters.
- Keep the core logic free of agent-framework imports: admission, batching, judge checks, fix-menu validation and MCP permission checks. Graph nodes are thin wrappers around plain functions.
- Every change to serving behavior re-runs the benchmark. Every change to Autopilot prompts, menus or models re-runs the scenario suite.
- Change infrastructure only through code: manifests, Helm, Terraform. Never `kubectl edit` or a cloud console.
  - One exception: `bench/benchmark.py` toggles `BATCHING_ENABLED` on the local cluster and restores it.
- Record significant decisions as a short ADR in `docs/adr/NNNN-title.md`, numbered after ADR-8 in the design doc. Latest: [0014](docs/adr/0014-workers-two-structured-calls.md).
- **`docs/code-map.md` must match the code.** Update it in the same change; its checklist says when.
- **`interview/` must match the code.**
  - Write `interview/M<n>-<name>.md` when a milestone is done, before its commit.
  - Update a milestone's doc whenever later work changes how that milestone behaves.
  - When the user asks about a past milestone, answer, then add the question (dated) and answer to that doc's Q&A log.
  - Log problems in the doc as they happen.
- Tests use synthetic fixtures with made-up values and never call a real model. Integration tests skip cleanly when Redis, Docker or the cluster isn't running.
- CLIs use exit codes 0 for ok, 1 for error, and 2 for refused or escalated.
- One branch per milestone (`m<n>-<name>`). Ask before pushing, deploying anywhere but the local Docker Desktop cluster, paid model calls, deleting data or sharing anything.

## 4. Current status

| Milestone | Status |
|---|---|
| M0 Baseline and skeleton | ✅ done 2026-12-27; merged to `main` 2026-12-29 |
| M1 Fix and measure | ✅ done 2026-12-29; merged to `main` 2026-12-29 (fast-forward through the 11 step branches) |
| M2 Adaptive platform | ✅ done 2026-12-31 (11 steps; step 4 dropped by measurement, ADR-0011); merged to `main` 2026-12-31 (fast-forward) |
| M3 MCP servers | ✅ done 2027-01-01 (10 steps); merged to `main` 2027-01-01 (fast-forward) |
| M4 Autopilot | in progress (plan approved 2027-01-01) |
| M5 to M6 | not started |

- **Deployed:** the k3d cluster `inferedge` is running (Compose stack stopped to save memory): production on Argo CD from `main` (M2 chart and `:local` images), staging from `make staging` (M3 chart, `:staging` images), and the four MCP servers in `autopilot` from `make mcp-deploy` with RBAC and NetworkPolicies. Stop it with `k3d cluster stop inferedge`; `docker compose up -d` brings Compose back for benchmarks.
- **M1 gate:** [bench/reports/m1-gate.md](bench/reports/m1-gate.md), v1 vs final alternating on compose, 2026-12-29.
- **M2 gate:** [bench/reports/m2-gate.md](bench/reports/m2-gate.md), M1 vs M2 alternating on compose, 2026-12-31.
- **M3 gate:** [bench/reports/m3-gate.md](bench/reports/m3-gate.md), `make test-permissions` on k3d, 2027-01-01: every write outside staging refused by the servers and by RBAC.
- **v1 baseline:** [bench/reports/baseline-v1.md](bench/reports/baseline-v1.md), 3 runs on 2026-12-27.

**Decisions**
- 2026-12-27: running example = the sentence "Pump pressure dropped below threshold" (request) and `MAX_WAIT_MS` raised from 10 to 500 in the ConfigMap (incident). Since 2026-12-29 the default is 0 (ADR-0011), so the incident is 0 → 500.
- 2026-12-27: GNU make on Windows (winget `ezwinports.make`) so `make` targets match CI.
- 2026-12-27: baselines use 3 repeat runs with median and range, after two identical runs differed 2.6x at 50 RPS.
- 2026-12-27: v1's old benchmark numbers kept in `bench/reports/v1-historical/`, labelled as having no commit or hardware recorded.
- 2026-12-27: M1 plan approved (11 steps, one branch and PR each; see design.md section 15 and the M1 interview doc when written).
- 2026-12-27: keep v1 metric names; only new metrics get the `inferedge_` prefix (baseline queries keep working).
- 2026-12-27: tracing backend is Jaeger all-in-one (one local pod, lowest memory).
- 2026-12-28: standing approval to push each `m1-*` step branch during M1.
- 2026-12-29: benchmarks run on Docker Compose with alternating builds (ADR-0010); Kubernetes off in Docker Desktop, `%USERPROFILE%\.wslconfig` caps the WSL VM at 3 GB.
- 2026-12-29: M2 plan approved (12 steps, design.md section 15). Kubernetes moves to k3d (lighter control plane, Traefik ingress); Argo CD in core mode; the small LLM is chosen by measurement.
- 2026-12-29: trace sample ratio 0.1 (1.0 cost 10–20% under overload).
- 2026-12-29 (M2): `ORT_INTRA_OP_THREADS=1` (8 threads in a 1.5-CPU container were throttled); capacity 99.9 RPS, admission limit 20; batching default no wait (ADR-0011); M2 step 4 (feedback controller) dropped.
- 2026-12-31 (M2): KEDA scales workers on offered texts/s (not queue depth, which flaps); the worker canary runs through Argo CD core and Argo Rollouts with analysis on the canary pods only.
- 2027-01-01: M3 plan approved (10 steps, design.md section 15): gateway API keys in M3, staging installed by Helm (not Argo CD), MCP audit log on a volume.
- 2027-01-01: M4 plan approved (11 steps, design.md section 15): Haiku 5.5 for live runs, $2 cap for all of M4 and $0.10 per incident; real PRs on this repo during gate runs only (user's fine-grained token, no merge); fault harness toggles Argo CD self-heal; alerts polled through prometheus-mcp.
- 2027-01-01 (M4 step 10): gate fault 3 is `ADMISSION_LIMIT` 10 → 2 (`capacity` → `set_admission_limit`), not a worker OOM; `ADMISSION_LIMIT: "10"` written into the chart (same value the gateway computed) so git holds it.

## 5. Commands

```bash
make help                      # list all targets
make dev                       # create .venv (Python 3.12) with worker, test, bench and model-tool deps
make model                     # export MiniLM (pinned revision) + tokenizer, parity gate, registry checksum check (exit 1 on mismatch)
.venv/Scripts/python model/registry_tool.py update   # after an intended new export: bump version in models/registry.yaml first
make api-keys                  # API keys per tenant into git-ignored secrets/ (api_keys.env holds the keys; make up/deploy run it)
make up                        # Docker Compose stack: gateway, worker, Redis, Prometheus (needs make model)
.venv/Scripts/python -m inferedge_mcp --stdio   # inferedge-mcp for Claude Code locally (env: INFEREDGE_GATEWAY_URL, INFEREDGE_API_KEY, MCP_STDIO_TOKEN, PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG, KILL_SWITCH=on)
make down                      # stop the Compose stack
make cluster                   # create the local k3d cluster (stop the compose stack first; Traefik on localhost:8088)
make deploy                    # production on k3d: import images + key Secret, then Argo CD from git + restarts (Helm with values-k3d.yaml only if Argo CD isn't installed)
make keda                      # install KEDA 2.21.2 on k3d; then make deploy HELM_ARGS="--set keda.enabled=true"
make deploy HELM_ARGS="--set llm.enabled=false --set tracing.enabled=false"   # lighter stack (memory)
make argo                      # Argo Rollouts + Argo CD core (pinned) on k3d; the cluster then follows charts/inferedge + values-k3d.yaml from git
make staging                   # staging copy in inferedge-staging (Helm, images :staging; not Argo CD, because k8s-mcp changes it)
make mcp-deploy                # the 4 MCP servers in namespace autopilot (builds images, Secrets from secrets/; k3d only)
make autopilot-deploy          # Autopilot + Postgres in autopilot (k3d only); add secrets/anthropic_api_key and secrets/github_token for live runs
make mcp-kill                  # emergency: every MCP write tool refuses at once; make mcp-unkill turns writes back on (Helm does not)
make lint                      # gofmt, go vet, golangci-lint, ruff check, ruff format --check
make fmt                       # format Go and Python in place
make typecheck                 # Pyright
make test                      # Go and Python tests (Redis tests skip without Redis)
make check                     # lint + typecheck + test, same as CI
kubectl port-forward -n inferedge svc/prometheus 9091:9090   # needed by the benchmark (run in a second terminal)
make bench                     # benchmark 10/50/100 RPS on Kubernetes -> bench/reports/<date>-<commit>-r<n>/
bash bench/ab_compose.sh old:<commit> new:<commit>  # alternating runs on compose (tag images inferedge-*:old/new first)
make test-rules                # promtool tests for the SLO rules (needs Docker)
make test-permissions          # M3 gate: writes outside staging refused by servers and RBAC (needs k3d + make staging + make mcp-deploy)
make smoke SMOKE_URL=http://host.docker.internal:18080   # k6 smoke test against compose (CI runs it on :8080)
.venv/Scripts/python prometheus/rules/gen_slo_rules.py   # after editing the SLO table: regenerate slo.yml + k8s ConfigMap
.venv/Scripts/python bench/aggregate.py bench/reports/<run>-r1 bench/reports/<run>-r2 bench/reports/<run>-r3   # median and range over runs
```

Autopilot scenario commands get added in M4 and M5.

## 6. Gotchas

- **Docker isn't running:** errors mention `dockerDesktopLinuxEngine` → start Docker Desktop.
- **Kubernetes refuses connections on 127.0.0.1:6443:** Kubernetes is off in Docker Desktop. Turn it on in Settings → Kubernetes.
- **Port 8080 is taken on this machine** by an Apache `httpd`. Set `GATEWAY_PORT=18080` in `.env` for Docker Compose. Kubernetes traffic uses ingress on port 80 instead.
- **`make` or `golangci-lint` not found in an old terminal:** open a new terminal after installing. They live in `%LOCALAPPDATA%\Microsoft\WinGet\Links` and `%USERPROFILE%\go\bin`.
- **Default `python` is 3.13:** use `.venv/Scripts/python` (created by `make dev` with 3.12).
- **gofmt reports every file:** Windows line endings in the working copy. The repo stores LF (`.gitattributes`). Fix once with `git rm --cached -r . && git reset --hard` on a clean tree, or strip CRs.
- **Export fails with `No module named 'onnxscript'`:** install `model/requirements.txt` (`make dev`).
- **`go test -race` fails on Windows:** it needs cgo and a C compiler. Plain `make test` skips `-race`; CI runs it.
- **Benchmark says PRE-FLIGHT FAILED for :9091:** start the Prometheus port-forward above (Kubernetes), or use `BENCH_PLATFORM=compose` with `BENCH_PROMETHEUS_URL=http://localhost:9090`.
- **An alert is still firing on a fresh compose Prometheus:** `--force-recreate` keeps its anonymous data volume. Use `docker compose up -d --force-recreate -V prometheus`.
- **Benchmark slower everywhere, even at 10 RPS:** check free memory first (`host memory` in each run's `machine.txt`). Under about 500 MB free the laptop pages and every number gets worse. Close apps, then compare against a control: deploy the old images and the new ones in turn and set `BENCH_DEPLOYED_COMMIT` (see `bench/reports/m1-step3-cache-key.md`).
- **kubectl can't reach a new k3d cluster (host.docker.internal times out):** create it with `--api-port 127.0.0.1:6550`, as `make cluster` does.
- **Memory runs out after building images on k3d:** the WSL VM keeps the build's file cache. Free it with `docker run --rm --privileged --pid=host redis:7.4.12-alpine sh -c "sync; echo 3 > /proc/sys/vm/drop_caches"` (deletes nothing).
- **Check what Argo CD follows:** `kubectl get application inferedge -n argocd -o jsonpath='{.spec.source.targetRevision}'` must say `main`. After M2's canary test it pointed at the deleted branch `m2-canary` and production silently stopped following git (M4 Problem 1); `make deploy` re-applies the Application from the repo.
- **Argo CD puts back a `helm upgrade` or ConfigMap edit on k3d:** the Application self-heals to git. Change the chart in git, or remove the Application (`kubectl delete -f deploy/argo/inferedge-app.yaml`; it has no finalizer, so the workloads stay) before `bench/dilution.py` or `make bench`.
- **`helm upgrade --wait` fails with `Rollout ... not ready`:** Helm 4 can't read Argo Rollouts status; the resources were applied. Let Argo CD manage the release.
- **Every `/v1/*` request returns 401:** the gateway needs `Authorization: Bearer <key>` since M3 step 2. Run `make api-keys` and use the key from `secrets/api_keys.env` (`INFEREDGE_API_KEY_DEV` for manual calls); the benchmark and k6 pick theirs up by themselves.
- **Never import an M3 gateway as `inferedge-gateway:local` while production follows a `main` without API keys:** the new gateway refuses to start without its keys file. Staging uses `:staging` for this reason; after M3 is merged, `make deploy` creates the production key Secret.
- **Python MCP tool errors start with `Error executing tool <name>: `** (the SDK adds it); match on `refused: <reason>` anywhere in the text, as Go servers send it bare.
- **A worker canary needs traffic:** the analysis counts requests reaching the canary pods, so a rollout with no load (for example restoring a template after a test) aborts as `canary-traffic` failed. Keep a light load running (`evals/harness/run.py` does) and retry the rollout.
- **Ingress requests return 404:** Traefik routes by host name; use `http://inferedge.local:8088` or send `Host: inferedge.local`.
