"""Batch dilution at 1, 2 and 4 worker replicas (design.md 7.5, M2 step 9).

At a fixed offered load, more replicas share the same requests, so each
worker sees fewer arrivals and forms smaller batches. This script measures
that: for each replica count it sets the worker Deployment's size through
Helm (`--set worker.replicas=N`, infrastructure as code), waits until the
gateway and Prometheus see every pod, then runs the benchmark's open-loop
load at each rate and records:

- average batch size over all workers (inference_batch_size sum / count),
- each pod's share of the texts (to show round_robin spreads the load),
- successful requests per second, p95 and error rate.

Needs the k3d cluster with the chart deployed (KEDA off) and
  kubectl port-forward -n inferedge svc/prometheus 9091:9090
Usage:
  BENCH_TARGET_URL=http://inferedge.local:8088/v1/inference \\
  .venv/Scripts/python bench/dilution.py 1 2 4
Writes bench/reports/<date>-<commit>-dilution-r<n>/. Restores 1 replica.
Exit codes: 0 ok, 1 error.
"""

from __future__ import annotations

import asyncio
import csv
import subprocess
import sys
import time
from dataclasses import asdict, dataclass

import aiohttp
import benchmark as b

NAMESPACE = "inferedge"
RELEASE = "inferedge"
CHART = str(b.REPO_DIR / "charts" / "inferedge")
READY_TIMEOUT_SECONDS = 300


@dataclass
class DilutionRow:
    replicas: int
    target_rps: int
    achieved_rps: float
    p95_ms: float
    error_rate: float
    average_batch_size: float
    pods_used: int
    max_pod_share: float  # largest share of texts one pod computed
    failures_by_kind: str


def helm_set_replicas(replicas: int) -> None:
    subprocess.run(
        [
            "helm", "upgrade", RELEASE, CHART, "-n", NAMESPACE,
            "--reuse-values", "--set", f"worker.replicas={replicas}",
            "--wait", "--timeout", "10m",
        ],
        check=True,
    )  # fmt: skip


async def per_pod(session: aiohttp.ClientSession, metric: str) -> dict[str, float]:
    rows = await b.prometheus_query(
        session, f'sum by (instance) ({metric}{{job="inferedge-worker"}})'
    )
    return {row["metric"].get("instance", "?"): float(row["value"][1]) for row in rows}


async def wait_for_workers(session: aiohttp.ClientSession, replicas: int) -> None:
    """Until the gateway's admission watcher and Prometheus both count N workers."""
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        gateway = await b.get_metric_value(session, "inferedge_workers_ready")
        scraped = await b.get_metric_value(session, 'count(up{job="inferedge-worker"} == 1)')
        if gateway == replicas and scraped == replicas:
            print(f"{replicas} workers ready (gateway and Prometheus agree)")
            return
        await asyncio.sleep(2)
    raise RuntimeError(f"gateway or Prometheus never saw {replicas} workers")


async def wait_until_all_pods_serve(session: aiohttp.ClientSession, replicas: int) -> None:
    """The gateway's gRPC connections are re-resolved after the worker's max
    connection age (30 s), so new pods get calls only after that. Send light
    traffic until every pod has computed something since this point."""
    before = await per_pod(session, "inference_batch_size_count")
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        await b.warm_up(session, 10)
        await asyncio.sleep(b.PROMETHEUS_SETTLE_SECONDS)
        now = await per_pod(session, "inference_batch_size_count")
        serving = sum(1 for pod, v in now.items() if v > before.get(pod, 0))
        if serving >= replicas:
            print(f"all {replicas} pods are getting calls")
            return
    raise RuntimeError(f"only some of {replicas} pods got calls")


async def measure(session: aiohttp.ClientSession, replicas: int, rate: int) -> DilutionRow:
    await b.wait_until_drained(session)
    sum0 = await per_pod(session, "inference_batch_size_sum")
    count0 = await per_pod(session, "inference_batch_size_count")

    results, elapsed = await b.run_open_loop_test(session, f"dilution-{replicas}", rate)
    await asyncio.sleep(b.PROMETHEUS_SETTLE_SECONDS)

    sum1 = await per_pod(session, "inference_batch_size_sum")
    count1 = await per_pod(session, "inference_batch_size_count")
    texts = {pod: sum1[pod] - sum0.get(pod, 0) for pod in sum1}
    batches = sum(count1[pod] - count0.get(pod, 0) for pod in count1)
    total_texts = sum(texts.values())

    result = b.build_result(f"dilution-{replicas}", rate, results, elapsed, None)
    row = DilutionRow(
        replicas=replicas,
        target_rps=rate,
        achieved_rps=round(result.achieved_rps, 1),
        p95_ms=round(result.p95_ms, 1),
        error_rate=round(result.error_rate, 3),
        average_batch_size=round(total_texts / batches, 2) if batches else 0.0,
        pods_used=sum(1 for v in texts.values() if v > 0),
        max_pod_share=round(max(texts.values()) / total_texts, 2) if total_texts else 0.0,
        failures_by_kind=result.failures_by_kind,
    )
    print(row)
    return row


async def run(replica_counts: list[int]) -> list[DilutionRow]:
    rows: list[DilutionRow] = []
    timeout = aiohttp.ClientTimeout(total=b.REQUEST_TIMEOUT_SECONDS)
    connector = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        for replicas in replica_counts:
            helm_set_replicas(replicas)
            await wait_for_workers(session, replicas)
            await wait_until_all_pods_serve(session, replicas)
            for rate in b.RATES:
                rows.append(await measure(session, replicas, rate))
    return rows


def save(rows: list[DilutionRow]) -> None:
    with open(b.RUN_DIR / "results.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(rows[0])), lineterminator="\n")
        writer.writeheader()
        writer.writerows(asdict(r) for r in rows)
    lines = [
        "Batch dilution (M2 step 9): fixed offered load, 1 to N worker replicas",
        "",
        "| Replicas | Offered RPS | Successful/s | p95 ms | Errors | Avg batch "
        "| Pods used | Largest pod share |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.replicas} | {r.target_rps} | {r.achieved_rps} | {r.p95_ms} | "
            f"{r.error_rate:.1%} | {r.average_batch_size} | {r.pods_used} | {r.max_pod_share:.0%} |"
        )
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


def main() -> int:
    replica_counts = [int(a) for a in sys.argv[1:]] or [1, 2, 4]
    b.prepare_run_dir("dilution")
    b.save_machine_info()
    try:
        rows = asyncio.run(run(replica_counts))
        save(rows)
        print(f"Saved to {b.RUN_DIR}")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        helm_set_replicas(1)
        b.append_machine_info(f"host memory at end: {b.host_memory()}")


if __name__ == "__main__":
    sys.exit(main())
