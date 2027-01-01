# ADR-0014: Hypothesis workers make two structured calls; code builds the evidence

**Status:** Accepted (2027-01-01, M4 step 4)

## Context

- Design 8.4 gives each hypothesis worker a tool subset and asks for one `Finding` whose evidence the judge can re-run (8.5).
- An open tool-calling loop lets the model write the numbers it reports, choose its own time ranges, and call tools any number of times. It also leans on forced tool choice, which clashes with always-on thinking on current Claude models.
- The core must stay free of agent-framework imports (CLAUDE.md), and tests must never call a real model.

## Decision

- **Two structured calls per worker:**
  1. `ToolPlan`: up to 4 read-only calls from the hypothesis's subset. Code drops anything outside the subset (never sent) and sets the absolute time window from the alert (30 minutes before it to its end); the model has no time field.
  2. `WorkerVerdict`: after code has run the calls, the model reads the evidence, numbered and wrapped as data (`<tool_result>`), and returns a verdict, a confidence and the **numbers** of the evidence it cites. Code attaches exactly those items to the `Finding`.
- **Evidence is built by code** from tool results (`evidence.py`): template, parameters, absolute range and computed values. A model can cite evidence but can't write it.
- **Repair once:** output that fails the schema or its checks (citing a missing item, a supported verdict without citations) gets one retry with the error; then the finding is `not_checked` (design 8.9). Timeouts (60 s), exhausted budgets and failed tools also become `not_checked`, never an exception.
- **Our own model interface** (`llm.LLM.structured`): the core sees only that. A scripted `FakeLLM` drives every test; LangChain adapters for Claude and Ollama come with the first live run.

## Consequences

- Cost is predictable: 2 model calls per worker, plus at most 2 repairs.
- The model can't fabricate evidence, pick a misleading time range or call tools outside its subset; all three are tested.
- A worker can't follow up on a surprising result with a new query in the same round. Deeper digging goes through the judge's "inconclusive, replan" path (at most 2 rounds).
