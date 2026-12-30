# M2 step 6 (`m2-reranker`): the reranker

**Change:** a cross-encoder reranker, `ms-marco-minilm-l6` (cross-encoder/ms-marco-MiniLM-L6-v2 at revision `233902d2`, Apache-2.0), added through the model registry with its own export and parity gate, and served as `POST /v1/rerank` over HTTP and gRPC. Commit `12683ff`.

## Parity

`model/verify_reranker_parity.py`: PyTorch logits against the worker's `RerankModel.score` for 2 queries and 7 passages: **max difference 0.0000048** (limit 0.001), same ranking for both queries. The export is deterministic (a second export gave the same checksums). Smoke test: the running example's three passages score -2.39, -11.35, -4.32 over both gRPC and HTTP.

## Cost per batch size (open question 1, second model)

`bench/batch_table.py --rerank` in the compose worker (`2026-12-29-12683ff-reranktable-r1`), short passages:

| batch | median ms | p90 ms | median ms per item |
|---|---|---|---|
| 1 | 6.75 | 7.28 | 6.75 |
| 2 | 11.32 | 15.46 | 5.66 |
| 3 | 15.56 | 25.72 | 5.19 |
| 4 | 19.8 | 23.14 | 4.95 |
| 5 | 24.82 | 28.1 | 4.96 |
| 6 | 28.9 | 34.63 | 4.82 |
| 7 | 33.36 | 35.47 | 4.77 |
| 8 | 37.84 | 41.11 | 4.73 |
| 9 | 41.85 | 44.8 | 4.65 |
| 10 | 46.31 | 48.46 | 4.63 |
| 11 | 51.03 | 57.5 | 4.64 |
| 12 | 54.76 | 60.91 | 4.56 |
| 13 | 59.0 | 65.28 | 4.54 |
| 14 | 64.04 | 70.07 | 4.57 |
| 15 | 68.1 | 72.42 | 4.54 |
| 16 | 73.74 | 90.63 | 4.61 |

- **Flatter than MiniLM:** 6.75 ms for one pair, about 4.6 ms per pair from a batch of 5 (32% less per item; MiniLM: 9.4 → 3.5 ms, 63%).
- A rerank request already scores its passages in one batch, so batching across requests has even less to gain. **Open question 1 is answered for both models: no waiting** (ADR-0011 updated).

## Load: `POST /v1/rerank`, 10 passages per request

`bench/sweep.py` with `SWEEP_ENDPOINT=rerank`, normal admission (interactive limit 10 texts), 2026-12-29 23:38 to 23:45. Sweep passages are longer than the table's (about 35 tokens per pair), and a cross-encoder's cost grows with length.

| Sweep | 5 RPS | 10 RPS | 20 RPS | 40 RPS |
|---|---|---|---|---|
| `reranksweep-r1` | 4.7/s, p95 214 ms, 6% rejected | 4.5/s, 55% | 6.4/s, 68% | 6.5/s, 84% |
| `reranksweep-r2` | 5.0/s, p95 165 ms, 1% | 5.0/s, 50% | 3.8/s, 81% | 4.9/s, 88% |
| `reranksweep-r3` | 5.0/s, p95 168 ms, 1% | 4.8/s, 53% | 4.9/s, 76% | 6.4/s, 84% |

- **Capacity at this input size: about 6.5 requests per second (65 passages per second),** p50 about 136 ms. Everything above that is rejected at once with `503 overloaded`, and admitted requests keep a p95 of about 160 to 170 ms.
- **That is admission working as designed:** each passage counts as one text, so a 10-passage request fills the interactive limit of 10 and reranks run one at a time; each takes longer than the 100 ms average budget the limit was sized for.
- A single request of short passages takes 45 ms end to end (40.7 ms in the worker), so a client with shorter passages gets proportionally more.

## Embedding path: step 5 against step 6

Step 5 (`f61e85e`) and step 6 (`12683ff`) alternating, full benchmark, 3 runs each, 2026-12-29 23:47 to 2026-12-30 00:13 (folders `2026-12-29-<commit>-r1`, `-r2` and `2026-12-30-<commit>-r1`). The benchmark sends only embeddings, so this checks that adding the reranker didn't slow them.

### Step 5

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 20 [19 to 21] | 39 [39 to 39] | 39 [39 to 39] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [15 to 16] | 28 [27 to 28] | 28 [27 to 28] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 93 [90 to 94] | 162 [149 to 164] | 157 [142 to 159] | 13.9% [11.8% to 15.6%] | 85.9 [84.1 to 87.7] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 32 [30 to 34] | 49 [49 to 50] | 49 [49 to 50] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 33 [33 to 34] | 47 [44 to 56] | 47 [44 to 56] | 0.0% [0.0% to 0.0%] | 50.0 [49.9 to 50.0] | 1.54 [1.50 to 1.60] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 77 [77 to 78] | 110 [108 to 116] | 109 [107 to 111] | 11.5% [10.3% to 11.6%] | 88.4 [88.2 to 89.5] | 5.34 [5.29 to 5.36] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 41 [40 to 41] | 41 [40 to 41] | 0.0% [0.0% to 0.0%] | 50.0 [49.9 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


### Step 6

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 18 [18 to 20] | 38 [38 to 38] | 38 [38 to 38] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 122] | 32 [27 to 227] | 32 [27 to 227] | 0.0% [0.0% to 3.8%] | 50.0 [48.1 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 94 [90 to 97] | 184 [166 to 186] | 179 [161 to 180] | 17.4% [16.7% to 18.9%] | 82.3 [80.6 to 82.9] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 31 [31 to 32] | 52 [50 to 53] | 52 [50 to 53] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.03 [1.00 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 34 [33 to 34] | 48 [46 to 52] | 48 [46 to 52] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.55 [1.55 to 1.56] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 78 [77 to 108] | 112 [107 to 320] | 109 [105 to 292] | 12.6% [11.1% to 44.4%] | 87.2 [55.5 to 88.8] | 5.28 [5.27 to 5.42] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 38 [37 to 41] | 38 [37 to 41] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


**Result: no meaningful change, one small difference.** Batched mode (the default) overlaps in every row (100 RPS: 88.4 against 87.2 successful per second). Unbatched at 100 RPS is about 4% lower with ranges just apart (85.9 [84.1 to 87.7] against 82.3 [80.6 to 82.9]; p95 162 against 184 ms). Step 6 doesn't touch that path and an idle second model uses no CPU, so this is noted and re-checked at the M2 gate rather than explained now.
