# The story of InferEdge

> Read this first. It follows one request and one incident through the whole project. Each chapter links to the milestone doc with the details. Numbers come from real runs only.

## The two characters

- **The request:** the sentence *"Pump pressure dropped below threshold"*. Some app wants it turned into 384 numbers (an embedding) so it can search for similar alerts.
- **The incident:** one day someone changes a config value, the batching wait `MAX_WAIT_MS`, from 10 ms to 500 ms. Everything gets slow. Who notices, and who fixes it?

## Chapter 0: v1, and an honest look at it (M0) ✅

v1 already worked. A Go gateway takes the request, checks a Redis cache, and passes it to a Python worker. The worker runs MiniLM on ONNX Runtime and returns the numbers.

Our sentence took **29 ms** of inference the first time. The second time it came straight from the cache.

Then I measured v1 under load, properly this time:
- **Failures counted.** The old benchmark had quietly left failed requests out of its latency numbers. Under overload, most requests were failing.
- **Repeat runs.** At 50 requests per second, a median **45–53% of requests failed** after waiting about 10 seconds.
- **The surprise: runs didn't agree.** At 50 requests per second, batching delivered anywhere from **8 to 44** requests per second from run to run. The best guess is that the worker keeps working on requests the gateway has already given up on, so useful work collapses.

**The incident in v1?** Nothing would notice. There are no alerts. A person would have to spot it, find the cause and fix it by hand.

M0 also made the project trustworthy to change. A fresh clone now builds. The model export has a parity gate that fails loudly. There are 51 automated checks in CI. The full baseline is in [bench/reports/baseline-v1.md](../bench/reports/baseline-v1.md).

➡️ Details: [M0-baseline.md](M0-baseline.md)

## Chapter 1: the platform protects itself (M1) ✅

Our sentence now arrives at `/v1/embed` with a **500 ms deadline**. The gateway checks its cache under a key that names the model and version, and stores answers as compact float32 bytes. If the worker is busy, the request is told "busy" in milliseconds instead of waiting 10 seconds.

The big lesson came halfway. **Deadlines alone made overload worse:** at 50 requests per second, successful requests fell from 30 to 2 per second, because the worker kept starting work it couldn't finish in time. The fix was **admission sized by Little's law:** I measured how much one worker sustains (19.9 requests per second within 200 ms) and let in only that much work. The same load then gave 30.8 successful requests per second.

The rest of M1:
- **Lanes:** interactive requests go first; bulk work still gets every 4th batch.
- **Reliable jobs:** a crashed worker no longer loses jobs. I killed it mid-job 10 times and every job finished.
- **Tracing:** our sentence now leaves one trace across both services, and its `request_id` is the trace ID.
- **SLO alerts:** an alert fires when latency or errors burn the budget too fast.

**The final comparison**, v1 and the final build alternating on the same stack: under overload, the p95 of successful requests fell from **8 to 9 seconds to 230 to 290 ms**. At 100 requests per second, useful throughput rose from **18 to 30** per second. One cost is written down too: about 8% less throughput at 50 requests per second with batching. (A second one, a slower tail at light load, turned out to be noise when I re-measured it in M2.)

**The incident in M1?** I raised `MAX_WAIT_MS` to 500. Successful requests slowed to about 320 ms, and the latency alert **fired after about 7 minutes**. With the normal value, it stayed quiet. Nobody fixes it automatically yet; that's M4.

The numbers are in [bench/reports/m1-gate.md](../bench/reports/m1-gate.md).

➡️ Details: [M1-fix-and-measure.md](M1-fix-and-measure.md)

## Chapter 2: measure, then scale (M2) ✅

M2 was supposed to be about adaptive batching. The biggest win came from somewhere else. While building a table of inference time per batch size, the numbers made no sense: a batch of 4 was faster than a batch of 3. The worker container may use 1.5 CPUs but sees 8 cores, and ONNX Runtime started **8 threads that kept getting throttled**. One setting fixed it, and one worker's measured capacity went from about **20 to 99.9 requests per second**.

Then the planned feature lost its own test. The **best fixed batching wait was 0 ms**: under load, requests queue while a batch runs, so batches form on their own, and waiting only leaves the worker idle. The adaptive rule couldn't beat it. I wrote that down as a decision (ADR-0011), made "don't wait" the default and dropped the planned controller.

Our sentence's path changed too:
- **gRPC** between gateway and worker, with the deadline as the gRPC deadline. It measured the same as HTTP.
- **More models:** a reranker for `/v1/rerank` and a small LLM (SmolLM2-360M, chosen by measurement) streaming `/v1/generate`.
- **Kubernetes again**, on k3d in about 1.5 GB instead of 3.8 GB, with a Helm chart.
- **Autoscaling:** KEDA adds workers when offered load rises. First the gateway, its admission math and Prometheus all had to learn that more than one worker exists.

**The final comparison**, M1 and M2 alternating on the same stack: at 50 requests per second, successful requests went from **25 to 50 per second** and failures from **49.6% to 0%**, with a p95 of **49 ms**. At 100 per second, from **30.6 to 84.8**.

**The incident in M2?** It now meets two gates before production. In CI, a k6 load test runs on every push, and `MAX_WAIT_MS=500` breaks all three of its thresholds. In the cluster, a worker change rolls out as a canary, and the same setting was **rolled back automatically 61 seconds** after the canary started.

The numbers are in [bench/reports/m2-gate.md](../bench/reports/m2-gate.md).

➡️ Details: [M2-adaptive-platform.md](M2-adaptive-platform.md)

## Chapter 3: tools for agents, with locks (M3) ✅

M3 builds what Autopilot will use to investigate: four MCP servers. **prometheus-mcp** answers questions about metrics, **k8s-mcp** reads the cluster and can change staging, **bench-mcp** replays load against staging, and **inferedge-mcp** offers the platform itself as tools.

The hard part isn't the tools; it's what a caller may do with them. Every call goes through one permission check, written in Go and in Python, and both versions must pass the same table of cases:
- **who you are:** a token, kept only as a hash;
- **what your role may call:** a table in the repo;
- **whether writes are on:** a kill switch, where an error means "no";
- **a record:** an audit line, written before the tool runs.

Then a second lock, outside the code: **Kubernetes RBAC**. k8s-mcp's account may write only three named objects in staging. A test asks Kubernetes 3,168 questions ("may this account do X?") and every answer matches the allow list. Then, with k8s-mcp's own token, it tries the running example's incident in production: **403**.

Our sentence now needs an API key, and each tenant has a rate limit. That cost nothing measurable. The incident can now be reproduced and fixed **in staging**: through k8s-mcp, `MAX_WAIT_MS` went to 500 and back to 0 there, while the same change in production was refused twice over.

A real run of the new tools also caught a bug from M1: Prometheus couldn't see the first burst of deadline drops after a restart, because the counter's series didn't exist yet. Fixed by starting every known series at 0.

The gate is one command, `make test-permissions`: [bench/reports/m3-gate.md](../bench/reports/m3-gate.md).

➡️ Details: [M3-mcp-servers.md](M3-mcp-servers.md)

## Chapters 4 to 6 ⏳

MCP servers that give agents safe tools (M3), Autopilot catching the `MAX_WAIT_MS` incident (M4), scoring it all honestly (M5), and VerifiedRAG as a real client (M6). These are written as each milestone finishes.
