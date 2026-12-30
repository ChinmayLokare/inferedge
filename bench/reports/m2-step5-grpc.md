# M2 step 5 (`m2-grpc`): gRPC between gateway and worker

**Change:** a `Worker.Infer` gRPC service (`proto/inferedge/v1/worker.proto`, embeddings as packed float32) next to the HTTP `/infer` endpoint; `WORKER_TRANSPORT` picks the transport. Over gRPC the request deadline is the gRPC deadline and trace context travels in gRPC metadata. Commit `f61e85e`.

**Checks:** the running example returns the same first value over gRPC (`-0.05241018161177635`); one trace shows gateway `POST /v1/embed` → gateway `Worker/Infer` → worker `Worker/Infer` → worker `embed` (batch 1, queue 11.3 ms, inference 9.3 ms); a 1 ms deadline gets `503 deadline_exceeded`.

**Method:** the same image with `WORKER_TRANSPORT=http` and `=grpc`, alternating on Docker Compose, 3 runs each, 2026-12-29 22:58 to 23:24. Free host memory at run start: 447 to 781 MB. Each cell: median [min to max].

## HTTP

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 19 [18 to 21] | 38 [38 to 40] | 38 [38 to 40] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 17] | 29 [26 to 30] | 29 [26 to 30] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 88 [87 to 109] | 194 [172 to 233] | 189 [167 to 217] | 19.1% [16.2% to 21.5%] | 80.0 [77.9 to 83.6] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [29 to 31] | 51 [51 to 52] | 51 [51 to 52] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 33 [33 to 38] | 48 [44 to 164] | 48 [44 to 163] | 0.0% [0.0% to 1.4%] | 50.0 [49.2 to 50.0] | 1.54 [1.51 to 1.90] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 79 [77 to 81] | 117 [115 to 118] | 116 [112 to 116] | 11.6% [10.9% to 12.4%] | 88.3 [87.4 to 88.9] | 5.42 [5.39 to 5.43] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 2 [2 to 3] | 43 [40 to 45] | 43 [40 to 45] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## gRPC

| mode | RPS | p50 ms | p95 ms (successes) | p95 ms (all) | error rate | achieved RPS | avg batch | cache hit rate |
|---|---|---|---|---|---|---|---|---|
| onnx_no_batching | 10 | 20 [18 to 22] | 39 [38 to 39] | 39 [38 to 39] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 50 | 16 [16 to 16] | 28 [27 to 124] | 28 [27 to 124] | 0.0% [0.0% to 0.2%] | 50.0 [49.6 to 50.0] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_no_batching | 100 | 98 [95 to 99] | 172 [149 to 190] | 166 [145 to 182] | 17.8% [13.4% to 20.3%] | 81.5 [79.0 to 86.3] | 1.00 [1.00 to 1.00] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 10 | 30 [28 to 31] | 50 [48 to 50] | 50 [48 to 50] | 0.0% [0.0% to 0.0%] | 10.0 [10.0 to 10.0] | 1.04 [1.04 to 1.04] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 50 | 33 [33 to 96] | 44 [43 to 334] | 44 [43 to 335] | 0.0% [0.0% to 17.9%] | 49.9 [41.0 to 50.0] | 1.52 [1.51 to 2.66] | 0.0% [0.0% to 0.0%] |
| onnx_dynamic_batching | 100 | 79 [78 to 80] | 118 [110 to 118] | 115 [109 to 115] | 11.2% [9.8% to 13.2%] | 88.6 [86.6 to 90.0] | 5.36 [5.32 to 5.46] | 0.0% [0.0% to 0.0%] |
| cache_heavy | 50 | 3 [2 to 3] | 40 [37 to 40] | 40 [37 to 40] | 0.0% [0.0% to 0.0%] | 50.0 [50.0 to 50.0] | n/a | 68.6% [68.6% to 68.6%] |


## Result: no measurable difference

Every row overlaps (100 RPS with batching: 88.3 [87.4 to 88.9] against 88.6 [86.6 to 90.0] successful per second, p95 117 against 118 ms). At this scale the transport's cost is small next to inference. **Default: gRPC**, as the design intends, for the typed contract and the real gRPC deadline; `WORKER_TRANSPORT=http` stays as a fallback.

This session is also the cleanest measurement of the M2 build so far: at 100 RPS with batching, 88 successful requests per second with a p95 of about 117 ms, against M1's final 29.2 and 266 ms (`m2-step2-batch-table.md`).
