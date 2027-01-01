# M3 step 2 (`m3-api-keys`): API keys and per-tenant rate limits

**Change:** every `/v1/*` request needs `Authorization: Bearer <key>`; the gateway looks up the key's SHA-256 in memory (tenant), then, after validation, takes one token per text from the tenant's bucket with one Lua script in Redis (50 ms timeout, fails open). Commit `8c915d0`.

**Checks (compose, 2027-01-01):** no key and a wrong key get `401 unauthorized`; the `dev` key returns the running example's embedding (first value -0.05241); two 64-text requests back to back from `dev` (burst 64, 50 texts/s) get 200 then `429 rate_limited` with `Retry-After: 2`; `/healthz` needs no key.

**Method:** M2's final images (`m2final`, commit `c87023e`; `main` has the same serving code) against the new gateway (`m3s2`, commit `8c915d0`) with the **same worker image**, alternating on Docker Compose (`bench/ab_compose.sh`), 3 runs each, 11:30 to 11:55. Jaeger was stopped for both arms to save memory (`OTEL_EXPORTER_OTLP_ENDPOINT` empty). The benchmark sends the `bench` tenant's key (1000 texts/s, so the limit never shapes a run; the runs measure the cost of the check). Each cell: median [min to max].

**Memory: the laptop was paging hard in every run** (free memory at run start 19 to 250 MB, 258 to 18,592 pages/s; each run's `machine.txt`). Absolute numbers here are worse than in earlier reports and shouldn't be compared with them. Both arms ran in turn under the same conditions, so the comparison between them still holds.

## Before: M2 final (`c87023e`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 21 [19 to 21] | 37 [37 to 39] | 37 [37 to 39] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 25] | 33 [25 to 161] | 33 [25 to 160] | 0.0% [0.0% to 0.3%] | 50.0 [49.8 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 100 [98 to 155] | 181 [172 to 281] | 175 [167 to 266] | 19.5% [17.3% to 43.4%] | 80.1 [56.5 to 82.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 28 [27 to 29] | 48 [39 to 51] | 48 [39 to 51] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 36 [33 to 36] | 69 [47 to 277] | 69 [47 to 274] | 0.0% [0.0% to 7.0%] | 50.0 [46.5 to 50.0] | 1.75 [1.52 to 1.87] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 81 [77 to 99] | 112 [107 to 177] | 111 [107 to 168] | 12.3% [11.5% to 27.4%] | 87.4 [72.4 to 88.4] | 5.35 [5.34 to 5.44] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 37 [36 to 38] | 37 [36 to 38] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |

## After: API keys and rate limits (`8c915d0`)

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 19 [18 to 19] | 38 [38 to 39] | 38 [38 to 39] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 18] | 47 [31 to 111] | 47 [31 to 111] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 98 [97 to 129] | 178 [170 to 263] | 171 [164 to 244] | 17.2% [16.8% to 35.5%] | 82.5 [63.9 to 83.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 29 [28 to 31] | 49 [47 to 49] | 49 [47 to 49] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 34 [33 to 34] | 49 [46 to 56] | 49 [46 to 56] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.54 [1.53 to 1.60] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 84 [80 to 94] | 116 [111 to 377] | 115 [110 to 343] | 14.0% [11.5% to 40.0%] | 85.9 [59.6 to 88.3] | 5.41 [5.37 to 5.48] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [3 to 3] | 35 [33 to 40] | 35 [33 to 40] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |

## Result

**No measurable cost.** Every row's ranges overlap. At 10 RPS, where the machine is least loaded, p95 is 38 vs 37 ms (no batching) and 49 vs 48 ms (batching); at 100 RPS throughput is 82.5 vs 80.1 (no batching) and 85.9 vs 87.4 (batching) requests/s. The wide 50 and 100 RPS ranges appear in both arms and follow the paging.

**Fail-open counter:** `max_over_time(inferedge_ratelimit_errors_total[40m])` was 1: at most one failed check per gateway start, the first request (dialing Redis and loading the script under paging took over 50 ms). Fixed in the follow-up commit by loading the script when the gateway starts; three restarts afterwards showed 0. That commit changes only startup, not the request path, so it wasn't re-benchmarked.
