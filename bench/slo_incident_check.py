"""Does the SLO alert catch the running-example incident?

The incident (CLAUDE.md decisions, 2026-12-27): someone raises the batching
wait MAX_WAIT_MS from its default (0 since ADR-0011; 10 in M1) to 500. Each
batch then waits up to 500 ms for more items, so at light load most
interactive requests take longer than the
200 ms latency SLO, and InteractiveLatencyBurnRateFast should fire.

Run against the compose stack after recreating the worker with the bad value:

    MAX_WAIT_MS=500 docker compose up -d --no-deps --force-recreate worker
    .venv/Scripts/python bench/slo_incident_check.py [timeout_seconds]
    docker compose up -d --no-deps --force-recreate worker     # restore 10

It sends RATE requests per second to POST /v1/embed (new text each time, no
deadline_ms, so the interactive default applies) and polls Prometheus until
the alert fires or TIMEOUT passes. Writes
bench/reports/<date>-<commit>-incident-r<n>/summary.txt and machine.txt.
Exit code 0 if the alert fired, 1 if not.
"""

import asyncio
import json
import sys
import time
import urllib.parse
import urllib.request

import aiohttp
import benchmark as b

EMBED_URL = b.TARGET_URL.rsplit("/v1/", 1)[0] + "/v1/embed"
ALERT = "InteractiveLatencyBurnRateFast"
RATE = 10
TIMEOUT_SECONDS = 600


def prometheus(query: str) -> list:
    url = f"{b.PROMETHEUS_URL}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)["data"]["result"]


def alert_state() -> str:
    for series in prometheus(f'ALERTS{{alertname="{ALERT}"}}'):
        if series["metric"].get("alertstate") == "firing":
            return "firing"
    return "pending" if prometheus(f'ALERTS{{alertname="{ALERT}"}}') else "inactive"


async def traffic(stop: asyncio.Event, stats: dict) -> None:
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        n = 0
        start = time.perf_counter()

        async def one(i: int) -> None:
            t = time.perf_counter()
            try:
                async with session.post(
                    EMBED_URL,
                    json={"texts": [f"incident {i} {time.time_ns()}"]},
                    headers=b.AUTH_HEADERS,
                ) as r:
                    await r.read()
                    stats["status"][r.status] = stats["status"].get(r.status, 0) + 1
                    if r.status == 200:
                        stats["latencies"].append((time.perf_counter() - t) * 1000)
            except Exception:
                stats["status"][0] = stats["status"].get(0, 0) + 1

        tasks = []
        while not stop.is_set():
            wait = start + n / RATE - time.perf_counter()
            if wait > 0:
                await asyncio.sleep(wait)
            tasks.append(asyncio.create_task(one(n)))
            n += 1
        await asyncio.gather(*tasks)


async def main(timeout_seconds: int) -> int:
    b.prepare_run_dir("incident")
    b.save_machine_info()
    stats: dict = {"status": {}, "latencies": []}
    stop = asyncio.Event()
    sender = asyncio.create_task(traffic(stop, stats))

    start = time.time()
    state, fired_after, pending_after = "inactive", None, None
    while time.time() - start < timeout_seconds:
        await asyncio.sleep(10)
        state = alert_state()
        elapsed = time.time() - start
        if state == "pending" and pending_after is None:
            pending_after = elapsed
        print(f"{elapsed:5.0f} s: {ALERT} {state}", flush=True)
        if state == "firing":
            fired_after = elapsed
            break
    stop.set()
    await sender

    latencies = sorted(stats["latencies"])
    ratio = prometheus("slo:interactive_latency:error_ratio_rate5m")
    lines = [
        f"Incident check: {ALERT} at {RATE} RPS",
        f"config: {b.compose_config()[0] if b.PLATFORM == 'compose' else 'k8s'}",
        f"responses by status: {stats['status']}",
        f"p50 / p95 of successes: {b.percentile(latencies, 50):.0f} / "
        f"{b.percentile(latencies, 95):.0f} ms"
        if latencies
        else "no successes",
        f"5m latency error ratio at the end: {ratio[0]['value'][1] if ratio else 'none'}",
        f"pending after: {pending_after:.0f} s" if pending_after else "never pending",
        f"firing after: {fired_after:.0f} s"
        if fired_after
        else f"did not fire in {timeout_seconds} s",
    ]
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    b.append_machine_info(f"host memory at end: {b.host_memory()}")
    print("\n".join(lines))
    return 0 if fired_after else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else TIMEOUT_SECONDS)))
