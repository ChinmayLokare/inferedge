"""KEDA scale demo (M2 step 9): workers follow the load up and back down.

Phases, with a sample every 5 s of worker replicas (Deployment spec and
ready), the gateway's ready-worker count, offered interactive texts/s and
jobs waiting in the stream:

  1. idle         30 s   expect 1 replica
  2. interactive  120 s  open-loop RATE RPS (default 100): expect
                         ceil(RATE / textsPerSecondPerWorker) replicas
  3. idle         150 s  expect a return to 1 after the scale-down window
  4. jobs         JOBS jobs of 16 texts submitted at once: the redis-streams
                  lag trigger adds workers until the backlog is gone

Needs the chart deployed with keda.enabled=true and
  kubectl port-forward -n inferedge svc/prometheus 9091:9090
Usage: BENCH_TARGET_URL=http://inferedge.local:8088/v1/inference \\
       .venv/Scripts/python bench/scale_demo.py
Writes bench/reports/<date>-<commit>-keda-r<n>/ (samples.csv, summary.txt,
machine.txt). Exit codes: 0 ok, 1 error, 2 the replicas did not follow.
"""

from __future__ import annotations

import asyncio
import csv
import math
import os
import subprocess
import sys
import time

import aiohttp
import benchmark as b

NAMESPACE = "inferedge"
RATE = int(os.getenv("DEMO_RATE", "100"))
TEXTS_PER_SECOND_PER_WORKER = float(os.getenv("DEMO_TEXTS_PER_WORKER", "70"))
JOBS = int(os.getenv("DEMO_JOBS", "300"))
GATEWAY = b.TARGET_URL.rsplit("/v1/", 1)[0]
SAMPLE_SECONDS = 5

samples: list[dict[str, object]] = []


def replicas() -> tuple[int, int]:
    out = subprocess.run(
        ["kubectl", "get", "deploy", "worker", "-n", NAMESPACE,
         "-o", "jsonpath={.spec.replicas} {.status.readyReplicas}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    return int(out[0]), int(out[1]) if len(out) > 1 else 0


async def sampler(session: aiohttp.ClientSession, phase: list[str], start: float) -> None:
    while True:
        spec, ready = replicas()
        sample = {
            "t_s": round(time.monotonic() - start),
            "phase": phase[0],
            "spec_replicas": spec,
            "ready_replicas": ready,
            "gateway_workers": await b.get_metric_value(session, "inferedge_workers_ready"),
            "offered_texts_per_s": round(
                await b.get_metric_value(
                    session, 'sum(rate(inferedge_offered_texts_total{lane="interactive"}[30s]))'
                ),
                1,
            ),
            "jobs_pending": await b.get_metric_value(session, "inferedge_jobs_pending"),
        }
        samples.append(sample)
        print(sample, flush=True)
        await asyncio.sleep(SAMPLE_SECONDS)


async def submit_jobs(session: aiohttp.ClientSession) -> None:
    async def one(i: int) -> None:
        texts = [f"InferEdge scale demo job {i} text {j} {time.time_ns()}" for j in range(16)]
        async with session.post(
            f"{GATEWAY}/v1/jobs", json={"texts": texts}, headers=b.AUTH_HEADERS
        ) as response:
            await response.read()

    await asyncio.gather(*(one(i) for i in range(JOBS)))


def peak(phase: str) -> int:
    return max((int(s["ready_replicas"]) for s in samples if s["phase"] == phase), default=0)  # type: ignore[arg-type]


def last(phase: str) -> int:
    rows = [s for s in samples if s["phase"] == phase]
    return int(rows[-1]["spec_replicas"]) if rows else 0  # type: ignore[arg-type]


async def run() -> int:
    phase = ["idle"]
    start = time.monotonic()
    timeout = aiohttp.ClientTimeout(total=b.REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=0)) as s:
        task = asyncio.create_task(sampler(s, phase, start))
        await asyncio.sleep(30)

        phase[0] = "interactive"
        b.TEST_DURATION_SECONDS = 120
        results, elapsed = await b.run_open_loop_test(s, "keda", RATE)
        load = b.build_result("keda", RATE, results, elapsed, None)

        phase[0] = "idle-after"
        await asyncio.sleep(150)

        phase[0] = "jobs"
        await submit_jobs(s)
        await asyncio.sleep(SAMPLE_SECONDS)
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            await asyncio.sleep(SAMPLE_SECONDS)
            backlog = await b.get_metric_value(s, "inferedge_jobs_pending")
            if backlog == 0 and samples[-1]["jobs_pending"] == 0:
                break
        task.cancel()

    want = math.ceil(RATE / TEXTS_PER_SECOND_PER_WORKER)
    lines = [
        f"KEDA scale demo (M2 step 9): {RATE} RPS interactive, then {JOBS} jobs x 16 texts",
        "",
        f"- interactive load: {load.achieved_rps:.1f} successful/s, p95 {load.p95_ms:.0f} ms, "
        f"errors {load.error_rate:.1%}",
        f"- peak ready replicas under interactive load: {peak('interactive')} (want {want})",
        f"- replicas at the end of the idle phase: {last('idle-after')} (want 1)",
        f"- peak ready replicas while jobs were waiting: {peak('jobs')} (want more than 1)",
    ]
    ok = peak("interactive") >= want and last("idle-after") == 1 and peak("jobs") > 1
    lines.append(f"- result: {'replicas followed the load' if ok else 'replicas did NOT follow'}")
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with open(b.RUN_DIR / "samples.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(samples[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(samples)
    print("\n".join(lines))
    return 0 if ok else 2


def main() -> int:
    b.prepare_run_dir("keda")
    b.save_machine_info()
    try:
        return asyncio.run(run())
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        b.append_machine_info(f"host memory at end: {b.host_memory()}")
        print(f"Saved to {b.RUN_DIR}")


if __name__ == "__main__":
    sys.exit(main())
