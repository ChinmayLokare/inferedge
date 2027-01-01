# interview/: InferEdge explained, milestone by milestone

This folder explains everything built in InferEdge in plain language, for interview prep. It always matches the code: when a change alters how a milestone behaves, that milestone's doc changes in the same commit.

## ⭐ Start here

Read **[00-the-story.md](00-the-story.md)** first: the whole project as one story. The milestone docs below hold the details.

## Format rules

- One doc per milestone: `M<n>-<name>.md`, written when the milestone is done.
- Every doc is split into **levels**, easy to hard: 🟢 → 🟡 → 🟠 → 🔴. Each level starts with a 🎯 goal and ends with a ✅ check.
- ⭐ marks the most important section: "Problems we hit and how we fixed them".
- 🎯 marks the interview questions and answers.
- 📝 marks the Q&A log: questions asked about a milestone after it was done, with dates.
- **Real values only.** Every number comes from a benchmark report, command output, Prometheus or an eval run, never from memory.

## Milestones

| Status | Milestone | One sentence | Doc |
|---|---|---|---|
| ✅ | M0 Baseline and skeleton | Made v1 reproducible from a clean clone, measured it honestly, and added tests and CI | [M0-baseline.md](M0-baseline.md) |
| ✅ | M1 Fix and measure | Deadlines, Little's-law admission, priority lanes, reliable jobs, tracing and SLO alerts, measured against v1 | [M1-fix-and-measure.md](M1-fix-and-measure.md) |
| ✅ | M2 Adaptive platform | Found the real bottleneck (threads vs a CPU limit), measured that "don't wait" beats adaptive batching, and added gRPC, a reranker, a small LLM, k3d with Helm, KEDA autoscaling, canaries and a k6 gate in CI | [M2-adaptive-platform.md](M2-adaptive-platform.md) |
| ✅ | M3 MCP servers | Four MCP servers for agents; every write outside staging refused by the servers and by RBAC, tested on the live cluster | [M3-mcp-servers.md](M3-mcp-servers.md) |
| ⏳ | M4 Autopilot | Multi-agent on-call: planner, workers, judge, fix in staging, PR (in progress) | [M4-autopilot.md](M4-autopilot.md) |
| ⏳ | M5 Evaluate and publish | 18 scenarios, a runbook baseline, results including failures | — |
| ⏳ | M6 VerifiedRAG integration | VerifiedRAG as a real client | — |

## The running example across milestones

```mermaid
flowchart LR
    subgraph req["Request: 'Pump pressure dropped below threshold'"]
        r0["M0: /v1/inference<br/>29 ms inference, then a cache hit"] --> r1["M1: /v1/embed, 500 ms deadline,<br/>one trace across both services"] --> r2["M2: gRPC, no batch wait,<br/>p95 49 ms at 50 RPS"] --> r3["M3: API key per tenant;<br/>also an MCP tool (inferedge-mcp)"]
    end
    subgraph inc["Incident: MAX_WAIT_MS raised to 500"]
        i0["M0: nothing notices"] --> i1["M1: latency SLO alert fires<br/>after 411 s"] --> i2["M2: k6 gate fails in CI;<br/>canary rolled back in 61 s"] --> i3["M3: reproduced and fixed in staging;<br/>refused in production twice"] --> i4["M4: Autopilot diagnoses<br/>and proposes revert_config"] --> i5["M5: scored in the eval suite"]
    end
```

## 60-second pitch

> **Problem:** a self-hosted embedding service has to stay predictable when traffic changes. My v1 had dynamic batching, a cache and admission control. When I measured it honestly, under overload it didn't slow down gracefully: at 50 requests per second, a median 45–53% of requests failed after waiting about 10 seconds. Batching at that load swung between 8 and 44 requests per second across runs.
>
> **Design:** v2 splits the problem into two loops. The fast loop handles deadlines, admission sized by Little's law, priority lanes and adaptive batching, all in deterministic code with no LLM. The slow loop is Autopilot, LangGraph agents that diagnose incidents through permission-checked MCP servers. They test a fix in staging and open a pull request for a human to approve.
>
> **Results so far:** M0 measured the honest baseline. M1 made overload predictable: in alternating runs against v1's own images, the p95 of successful requests under overload fell from 8 to 9 seconds to 230 to 290 ms, rejected requests get an answer in milliseconds, and useful throughput at 100 requests per second rose from 18 to 30 per second. Killing a worker mid-job lost no job in 10 tries, and the running-example misconfiguration now fires an SLO alert. It cost about 8% of throughput at 50 RPS with batching, which I report alongside. M2 found the real bottleneck, ONNX Runtime threads fighting a container CPU limit: at 50 requests per second, successful requests doubled to 50 per second with no failures. The planned adaptive batcher lost to not waiting at all, and I report that too. The running-example misconfiguration is now stopped twice before production: by a k6 load test in CI and by a canary that rolled it back in 61 seconds.

## Where else to look

| What | Where |
|---|---|
| Design doc (architecture, schemas, milestones) | [docs/design.md](../docs/design.md) |
| Code map (diagrams of how the code connects) | [docs/code-map.md](../docs/code-map.md) |
| Decisions | design doc section 16; later ones in [docs/adr/](../docs/adr/) |
| Benchmark reports | [bench/reports/](../bench/reports/), summary in [baseline-v1.md](../bench/reports/baseline-v1.md) |
| v1 as originally built | [docs/InferEdge_High_Level_Design.md](../docs/InferEdge_High_Level_Design.md) |
