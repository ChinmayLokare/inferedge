# ADR-0011: Batch without waiting by default; keep the adaptive policy as an option

**Status:** Accepted (2026-12-29, M2 step 3)

## Context

- After ONNX Runtime was limited to one thread (M2 Problem 1), inference costs 9.4 ms for 1 text and 55.9 ms for 16: about 3.8 ms per text from a batch of 5 on, so bigger batches save little more (`models/batch_table.yaml`).
- A search over fixed waits of 0, 2, 5, 10 and 20 ms (3 runs each, batching only) found **0 ms best at 10, 50 and 100 RPS** ([bench/reports/m2-step3-adaptive-batcher.md](../../bench/reports/m2-step3-adaptive-batcher.md)). Under load, batches still form on their own while the previous batch runs (8.7 texts at 100 RPS).
- The design's adaptive rule (section 7.4) lost to 0 ms at 50 and 100 RPS. A revised rule that only waits when the worker is nearly saturated matched 0 ms within the ranges but had a 14% lower median throughput at 100 RPS.

## Decision

- **Default:** `BATCH_POLICY=fixed`, `MAX_WAIT_MS=0` (work-conserving batching).
- The adaptive policy stays in the code behind `BATCH_POLICY=adaptive`, with its table test and gate numbers, for models whose cost per item falls more steeply with batch size.
- **Open question 1 (rules versus a feedback controller):** for MiniLM on this hardware neither can beat not waiting, so M2 step 4 (the controller) is dropped. The question is re-tested with the reranker in step 6.
- **Re-tested with the reranker (M2 step 6):** its cost per pair flattens even sooner (6.75 ms for 1, about 4.6 ms from 5 on; MiniLM 9.4 → 3.5 ms), and each rerank request already batches its own passages, so the reranker runs without cross-request batching too ([bench/reports/m2-step6-reranker.md](../../bench/reports/m2-step6-reranker.md)).
- The running-example incident becomes `MAX_WAIT_MS` raised from 0 to 500.

## Consequences

- The fastest response at light load and the highest measured throughput, with one less setting to tune.
- If a heavier model shows a steeper batch-cost curve, adaptive batching is a config change plus a gate run, not new code.
