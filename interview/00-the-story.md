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

## Chapters 2 to 6 ⏳

Adaptive batching (M2), MCP servers that give agents safe tools (M3), Autopilot catching the `MAX_WAIT_MS` incident (M4), scoring it all honestly (M5), and VerifiedRAG as a real client (M6). These are written as each milestone finishes.
