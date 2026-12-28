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

## Chapter 1: the platform protects itself (M1) ⏳

*Next.* Our sentence gets a deadline (500 ms). If it can't be answered in time, it's rejected in milliseconds instead of failing after 10 seconds, and the worker never wastes effort on it. Jobs stop getting lost when a worker crashes. Every claim will be measured against the Chapter 0 baseline.

## Chapters 2 to 6 ⏳

Adaptive batching (M2), MCP servers that give agents safe tools (M3), Autopilot catching the `MAX_WAIT_MS` incident (M4), scoring it all honestly (M5), and VerifiedRAG as a real client (M6). These are written as each milestone finishes.
