# M2 step 7 (`m2-small-llm`): the small LLM (design open question 2)

**Change:** text generation with a small LLM served by llama.cpp (image pinned by digest: `ghcr.io/ggml-org/llama.cpp@sha256:f4f011fb…`, version 1.2.0-dev, build 13741, commit `96585a55b`, built 2026-12-28), and `POST /v1/generate` streaming tokens as server-sent events with its own admission gate (4 streams).

**Candidates** (`models/llm_candidates.yaml`), all Apache-2.0 from the model makers' own repositories, pinned to a revision:

| Name | File | Size |
|---|---|---|
| qwen2.5-0.5b-instruct-q4km | Qwen/Qwen2.5-0.5B-Instruct-GGUF, Q4_K_M | 491 MB |
| smollm2-360m-instruct-q8 | HuggingFaceTB/SmolLM2-360M-Instruct-GGUF, Q8_0 | 386 MB |
| qwen3-0.6b-q8 | Qwen/Qwen3-0.6B-GGUF, Q8_0 (thinking turned off) | 639 MB |

**Method:** `bench/llm_bench.py` starts each candidate alone in the pinned image with 2 CPUs, 1.5 GB, 2 threads and 8 slots (compose stack stopped), and sends 1, 4 and 8 concurrent streaming chat requests (max 128 tokens, temperature 0), 3 rounds per level. Tokens per second per stream are llama.cpp's own timings; memory is `docker stats`. Each cell: median [min to max] over rounds.

## First run: invalid (prompt cache)

`2026-12-30-3f458e0-llm-r1` sent the same prompt every time. llama.cpp caches each slot's prompt, so most requests only processed one new token: its "32 ms to first token" for Qwen2.5 was a cache hit. On that run Qwen2.5 looked best at 4 streams and was chosen first. Kept for the record, not used (M2 Problem 4).

## Second run: a unique prompt per request

Run `2026-12-30-9a5203b-llm-r1`.

| model | streams | first token ms | tok/s per stream | tok/s total | memory MB loaded/end |
|---|---|---|---|---|---|
| qwen2.5-0.5b-instruct-q4km | 1 | 297.7 [289.9 to 298.1] | 23.8 [22.1 to 29.5] | 19.1 [18.2 to 22.5] | 162 / 201 |
| qwen2.5-0.5b-instruct-q4km | 4 | 1089.4 [1029.6 to 1155.0] | 15.7 [15.7 to 16.1] | 36.0 [32.9 to 38.2] | 162 / 201 |
| qwen2.5-0.5b-instruct-q4km | 8 | 2132.4 [1921.4 to 2171.0] | 7.9 [7.7 to 8.1] | 36.0 [35.7 to 36.3] | 162 / 201 |
| smollm2-360m-instruct-q8 | 1 | 251.3 [232.2 to 267.1] | 35.2 [31.8 to 36.1] | 25.2 [23.5 to 25.6] | 210 / 312 |
| smollm2-360m-instruct-q8 | 4 | 850.4 [799.2 to 922.2] | 20.0 [16.5 to 20.1] | 40.2 [38.2 to 44.6] | 210 / 312 |
| smollm2-360m-instruct-q8 | 8 | 1741.1 [1736.7 to 1801.3] | 13.3 [13.1 to 14.0] | 46.9 [46.7 to 48.7] | 210 / 312 |
| qwen3-0.6b-q8 | 1 | 347.0 [337.4 to 402.9] | 22.3 [21.6 to 22.6] | 16.0 [15.5 to 16.4] | 678 / 1168 |
| qwen3-0.6b-q8 | 4 | 1429.5 [1351.2 to 1668.0] | 11.9 [10.2 to 12.1] | 25.2 [18.9 to 26.1] | 678 / 1168 |
| qwen3-0.6b-q8 | 8 | 2995.5 [2909.8 to 3095.2] | 8.0 [7.8 to 8.2] | 28.1 [27.3 to 28.8] | 678 / 1168 |


Sample answers (prompt: An alert says: 'Pump pressure dropped below threshold'. In two short sentences, say what an operator should check first.):

- qwen2.5-0.5b-instruct-q4km: "An operator should check if the pump's pressure is within the safe range before checking if the pressure has dropped below the threshold."
- smollm2-360m-instruct-q8: "An operator should check the pump's pressure drop threshold and the pump's pressure drop reading."
- qwen3-0.6b-q8: 'Check the pressure gauge on the pump.  \nCheck the pressure indicator on the control panel.'

**Decision: SmolLM2-360M-Instruct Q8_0.** It is the fastest at every concurrency: at 4 streams, the generation admission limit, 20.0 tokens/s per stream and 40.2 in total against Qwen2.5's 15.7 and 36.0, and the first token in 850 against 1,089 ms. It uses a little more memory (210 to 312 MB against 162 to 201 MB, as `docker stats` reports them; the weights are memory-mapped). Qwen3-0.6B is slowest and largest. All three answered the pump question sensibly; quality wasn't scored. In the registry as `smollm2-360m-instruct-q8` with its sha256; `make model` fetches it.

## Through the gateway, with the whole stack running

`POST /v1/generate`, warm, unique prompts, 64 max tokens (command output, 2026-12-30):

- One request at a time: first token 569 to 1,248 ms, 30.3 to 36.1 tokens/s.
- Four at once: first token 1,958 to 3,569 ms, 17.9 to 20.7 tokens/s per stream.
- Five at once: four stream and the fifth gets `503 overloaded` immediately.
- Sample: "An operator should check the pump's pressure level for a drop below the expected threshold."

The first token takes longer here than in the isolated benchmark (251 ms), with the rest of the stack sharing the machine; decode speed matches. Prompt processing, not decoding, dominates time to first token on 2 CPUs.

**Embedding path:** step 7 adds a route, a separate admission gate and an idle container; the embedding code path is unchanged, so no separate embedding A/B was run. The M2 gate covers the final build.
