"""Rate sweep: how many requests per second can one worker sustain?

Sends open-loop traffic to POST /v1/embed (one new text per request, so no
cache hits) at rising rates, waiting for the worker to drain before each.
Requests carry a long deadline (SWEEP_DEADLINE_MS) so the deadline doesn't
decide the answer; the client gives up after REQUEST_TIMEOUT_SECONDS.

Sustainable throughput is the succeeded/s at the highest offered rate
where that rate and every lower one pass: at least SUSTAIN_FRACTION of
requests succeed and the p95 of successes is at most SUSTAIN_P95_MS. The
p95 bar is the admission latency target (200 ms), so the result is the
throughput at which requests still meet it. Requiring every lower rate to
pass keeps a lucky high rate after a failed one from counting (the first
sweep passed 45 RPS after failing 35 and 40). M1 step 6 sizes admission
from it with Little's law.

Writes bench/reports/<date>-<commit>-sweep-r<n>/ with sweep.csv,
summary.txt and machine.txt. Needs the same setup as benchmark.py
(cluster deployed, Prometheus port-forward for the pre-flight).

Usage: .venv/Scripts/python bench/sweep.py [rate ...]
"""

import asyncio
import csv
import os
import sys
import time
from dataclasses import dataclass

import aiohttp
import benchmark as b

# SWEEP_ENDPOINT=rerank sweeps POST /v1/rerank instead, with
# SWEEP_PASSAGES passages per request (M2 step 6).
ENDPOINT = os.getenv("SWEEP_ENDPOINT", "embed")
PASSAGES = int(os.getenv("SWEEP_PASSAGES", "10"))
EMBED_URL = b.TARGET_URL.rsplit("/v1/", 1)[0] + f"/v1/{ENDPOINT}"
DEFAULT_RATES = [10, 15, 20, 25, 30, 35, 40, 45, 50, 60]
STEP_SECONDS = 20
SWEEP_DEADLINE_MS = 30000
SUSTAIN_FRACTION = 0.95
SUSTAIN_P95_MS = 200.0  # = ADMISSION_LATENCY_TARGET_MS


@dataclass
class StepResult:
    offered_rps: int
    sent: int
    succeeded: int
    error_rate: float
    achieved_rps: float
    p50_ms: float
    p95_ms: float
    failures: str


async def send(session: aiohttp.ClientSession, text: str) -> tuple[int, float]:
    start = time.perf_counter()
    try:
        if ENDPOINT == "rerank":
            body = {
                "query": text,
                "passages": [f"{text} passage {i} about valves and pumps" for i in range(PASSAGES)],
                "deadline_ms": SWEEP_DEADLINE_MS,
            }
        else:
            body = {"texts": [text], "deadline_ms": SWEEP_DEADLINE_MS}
        async with session.post(EMBED_URL, json=body, headers=b.AUTH_HEADERS) as response:
            await response.read()
            return response.status, (time.perf_counter() - start) * 1000
    except Exception:
        return 0, (time.perf_counter() - start) * 1000


async def run_step(session: aiohttp.ClientSession, rate: int) -> StepResult:
    interval = 1.0 / rate
    total = rate * STEP_SECONDS
    tasks = []
    start = time.perf_counter()
    for index in range(total):
        wait = start + index * interval - time.perf_counter()
        if wait > 0:
            await asyncio.sleep(wait)
        text = f"sweep {rate} rps request {index} {time.time_ns()} pump pressure reading"
        tasks.append(asyncio.create_task(send(session, text)))
    results = await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - start

    ok = sorted(latency for status, latency in results if status == 200)
    failures: dict[str, int] = {}
    for status, _ in results:
        if status != 200:
            failures[str(status)] = failures.get(str(status), 0) + 1

    return StepResult(
        offered_rps=rate,
        sent=total,
        succeeded=len(ok),
        error_rate=1 - len(ok) / total,
        achieved_rps=len(ok) / elapsed,
        p50_ms=b.percentile(ok, 50) if ok else 0.0,
        p95_ms=b.percentile(ok, 95) if ok else 0.0,
        failures=";".join(f"{k}:{v}" for k, v in sorted(failures.items())) or "none",
    )


def passes(r: StepResult) -> bool:
    return r.achieved_rps >= SUSTAIN_FRACTION * r.offered_rps and r.p95_ms <= SUSTAIN_P95_MS


def sustainable(results: list[StepResult]) -> StepResult | None:
    """The last passing rate before the first failing one (rates ascending)."""
    best = None
    for r in sorted(results, key=lambda r: r.offered_rps):
        if not passes(r):
            break
        best = r
    return best


async def main(rates: list[int]) -> None:
    b.prepare_run_dir("sweep" if ENDPOINT == "embed" else f"{ENDPOINT}sweep")
    b.save_machine_info()

    timeout = aiohttp.ClientTimeout(total=b.REQUEST_TIMEOUT_SECONDS)
    connector = aiohttp.TCPConnector(limit=1000)
    results: list[StepResult] = []
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        await b.preflight(session)
        # Without a warm-up the first rate pays for cold start (sweep r1: 10 RPS p95 346 ms).
        await b.warm_up(session, 20)
        for rate in rates:
            await b.wait_until_drained(session)
            result = await run_step(session, rate)
            results.append(result)
            print(
                f"{rate:>4} RPS offered: {result.achieved_rps:6.1f} succeeded/s, "
                f"p95 {result.p95_ms:8.0f} ms, errors {result.error_rate:6.1%} ({result.failures})",
                flush=True,
            )

    with (b.RUN_DIR / "sweep.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow([f for f in StepResult.__dataclass_fields__])
        for r in results:
            writer.writerow([getattr(r, f) for f in StepResult.__dataclass_fields__])

    best = sustainable(results)
    lines = [
        "InferEdge rate sweep",
        f"endpoint: {EMBED_URL}, deadline_ms {SWEEP_DEADLINE_MS}, {STEP_SECONDS} s per rate",
        f"sustainable = highest rate that, with every lower rate, has >= "
        f"{SUSTAIN_FRACTION:.0%} succeeding and p95 <= {SUSTAIN_P95_MS:.0f} ms",
        "",
        "| offered RPS | succeeded/s | error rate | p50 ms | p95 ms | failures |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.offered_rps} | {r.achieved_rps:.1f} | {r.error_rate:.1%} | {r.p50_ms:.0f} "
        f"| {r.p95_ms:.0f} | {r.failures} |"
        for r in results
    ]
    lines += [
        "",
        f"sustainable throughput: {best.achieved_rps:.1f} RPS (offered {best.offered_rps})"
        if best
        else "sustainable throughput: none of the rates passed",
        f"peak succeeded/s: {max(r.achieved_rps for r in results):.1f}",
    ]
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    b.append_machine_info(f"host memory at end: {b.host_memory()}")
    print("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(main([int(r) for r in sys.argv[1:]] or DEFAULT_RATES))
