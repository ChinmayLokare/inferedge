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
| ⏳ | M1 Fix and measure | Deadlines, per-lane admission, reliable jobs, and the other section 5 gaps | — |
| ⏳ | M2 Adaptive platform | Adaptive batching, gRPC, autoscaling, multi-model, canaries | — |
| ⏳ | M3 MCP servers | Tools for agents, with permissions enforced by servers and RBAC | — |
| ⏳ | M4 Autopilot | Multi-agent on-call: planner, workers, judge, fix in staging, PR | — |
| ⏳ | M5 Evaluate and publish | 18 scenarios, a runbook baseline, results including failures | — |
| ⏳ | M6 VerifiedRAG integration | VerifiedRAG as a real client | — |

## The running example across milestones

```mermaid
flowchart LR
    subgraph req["Request: 'Pump pressure dropped below threshold'"]
        r0["M0: /v1/inference<br/>29 ms inference, then a cache hit"] --> r1["M1: /v1/embed with a deadline<br/>(to measure)"] --> r2["M2: adaptive batch, gRPC<br/>(to measure)"]
    end
    subgraph inc["Incident: MAX_WAIT_MS 10 → 500"]
        i0["M0-M3: no alert yet"] --> i4["M4: Autopilot diagnoses<br/>and proposes revert_config"] --> i5["M5: scored in the eval suite"]
    end
```

## 60-second pitch

> **Problem:** a self-hosted embedding service has to stay predictable when traffic changes. My v1 had dynamic batching, a cache and admission control. When I measured it honestly, under overload it didn't slow down gracefully: at 50 requests per second, a median 45–53% of requests failed after waiting about 10 seconds. Batching at that load swung between 8 and 44 requests per second across runs.
>
> **Design:** v2 splits the problem into two loops. The fast loop handles deadlines, admission sized by Little's law, priority lanes and adaptive batching, all in deterministic code with no LLM. The slow loop is Autopilot, LangGraph agents that diagnose incidents through permission-checked MCP servers. They test a fix in staging and open a pull request for a human to approve.
>
> **Results so far:** M0 measured the honest baseline (3 runs per setting, median and range) and put 51 automated checks in CI. M1 results go here once measured.

## Where else to look

| What | Where |
|---|---|
| Design doc (architecture, schemas, milestones) | [docs/design.md](../docs/design.md) |
| Code map (diagrams of how the code connects) | [docs/code-map.md](../docs/code-map.md) |
| Decisions | design doc section 16; later ones in [docs/adr/](../docs/adr/) |
| Benchmark reports | [bench/reports/](../bench/reports/), summary in [baseline-v1.md](../bench/reports/baseline-v1.md) |
| v1 as originally built | [docs/InferEdge_High_Level_Design.md](../docs/InferEdge_High_Level_Design.md) |
