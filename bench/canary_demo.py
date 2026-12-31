"""Canary demo (M2 step 10): follow one Argo Rollouts canary to its end.

Start it, then push a commit that changes the worker's pod template (for
example `worker.env` in charts/inferedge/values-k3d.yaml). Argo CD syncs the
commit, Argo Rollouts starts a canary, and this script:

- sends steady open-loop load through the ingress (DEMO_RATE, default 30 RPS)
  so the canary analysis has traffic to judge,
- samples the Rollout every 5 s (phase, step, stable and canary pod hashes,
  canary and stable pods, abort flag, latest analysis run phase),
- stops when the canary is promoted (stable hash = the new hash, Healthy) or
  aborted (rolled back to the old pods).

Needs: the chart from Argo CD with rollouts.enabled, and
  kubectl port-forward -n inferedge svc/prometheus 9091:9090
Usage: BENCH_TARGET_URL=http://inferedge.local:8088/v1/inference \\
       .venv/Scripts/python bench/canary_demo.py <label>
Writes bench/reports/<date>-<commit>-canary-<label>-r<n>/.
Exit codes: 0 promoted, 2 rolled back, 1 error or timeout.
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import subprocess
import sys
import time

import aiohttp
import benchmark as b

NAMESPACE = "inferedge"
RATE = int(os.getenv("DEMO_RATE", "30"))
START_TIMEOUT_SECONDS = 600  # Argo CD polls git every 3 minutes
FINISH_TIMEOUT_SECONDS = 900
SAMPLE_SECONDS = 5


def kubectl_json(*args: str) -> dict:
    out = subprocess.run(
        ["kubectl", "-n", NAMESPACE, *args, "-o", "json"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return json.loads(out)


def rollout_state() -> dict[str, object]:
    ro = kubectl_json("get", "rollout", "worker")
    status = ro.get("status", {})
    pods = kubectl_json("get", "pods", "-l", "app=worker")["items"]
    stable = status.get("stableRS", "")
    current = status.get("currentPodHash", "")
    by_hash: dict[str, int] = {}
    for pod in pods:
        ready = any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in pod.get("status", {}).get("conditions", [])
        )
        if ready and pod["metadata"].get("deletionTimestamp") is None:
            h = pod["metadata"]["labels"].get("rollouts-pod-template-hash", "")
            by_hash[h] = by_hash.get(h, 0) + 1
    runs = kubectl_json("get", "analysisrun")["items"]
    runs.sort(key=lambda r: r["metadata"]["creationTimestamp"])
    latest = runs[-1] if runs else {}
    return {
        "phase": status.get("phase", ""),
        "step": status.get("currentStepIndex", ""),
        "abort": bool(status.get("abort", False)),
        "stable_hash": stable,
        "canary_hash": current,
        "stable_pods": by_hash.get(stable, 0),
        "canary_pods": by_hash.get(current, 0) if current != stable else 0,
        "analysis": latest.get("status", {}).get("phase", ""),
        "analysis_message": latest.get("status", {}).get("message", ""),
    }


async def steady_load(session: aiohttp.ClientSession, stop: asyncio.Event, results: list) -> None:
    interval = 1.0 / RATE
    index = 0
    tasks: list[asyncio.Task] = []
    next_at = time.perf_counter()
    while not stop.is_set():
        tasks.append(
            asyncio.create_task(b.send_request(session, b.unique_text("canary", RATE, index)))
        )
        index += 1
        next_at += interval
        await asyncio.sleep(max(0.0, next_at - time.perf_counter()))
    results.extend(await asyncio.gather(*tasks))


async def run(label: str) -> int:
    samples: list[dict[str, object]] = []
    start_state = rollout_state()
    old_hash = start_state["stable_hash"]
    print(f"stable pods are {old_hash}; waiting for a canary (push the change now)")
    stop = asyncio.Event()
    results: list = []
    timeout = aiohttp.ClientTimeout(total=b.REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=0)) as s:
        load = asyncio.create_task(steady_load(s, stop, results))
        t0 = time.monotonic()
        outcome = "timeout"
        new_hash = ""
        while time.monotonic() - t0 < START_TIMEOUT_SECONDS + FINISH_TIMEOUT_SECONDS:
            state = rollout_state()
            state["t_s"] = round(time.monotonic() - t0)
            samples.append(state)
            print(state, flush=True)
            if not new_hash and state["canary_hash"] not in ("", old_hash):
                new_hash = str(state["canary_hash"])
                print(f"canary {new_hash} started")
            if not new_hash and time.monotonic() - t0 > START_TIMEOUT_SECONDS:
                break
            if new_hash and state["stable_hash"] == new_hash and state["phase"] == "Healthy":
                outcome = "promoted"
                break
            if new_hash and state["abort"] and state["canary_pods"] == 0:
                outcome = "rolled back"
                break
            await asyncio.sleep(SAMPLE_SECONDS)
        stop.set()
        await load

    result = b.build_result(f"canary-{label}", RATE, results, max(1.0, time.monotonic() - t0), None)
    started = next((x["t_s"] for x in samples if x["canary_hash"] == new_hash and new_hash), None)
    ended = samples[-1]["t_s"] if samples else None
    lines = [
        f"Canary demo ({label}): {outcome}",
        "",
        f"- old stable pods: {old_hash}; canary pods: {new_hash or 'none started'}",
        f"- canary started at {started} s, ended at {ended} s (sampled every {SAMPLE_SECONDS} s)",
        f"- last analysis run: {samples[-1]['analysis'] if samples else ''} "
        f"{samples[-1]['analysis_message'] if samples else ''}".rstrip(),
        f"- steady load during the demo: {RATE} RPS offered, "
        f"{result.achieved_rps:.1f} successful/s, p95 {result.p95_ms:.0f} ms, "
        f"errors {result.error_rate:.1%} ({result.failures_by_kind or 'none'})",
    ]
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with open(b.RUN_DIR / "samples.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(samples[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(samples)
    print("\n".join(lines))
    return {"promoted": 0, "rolled back": 2}.get(outcome, 1)


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 else "change"
    b.prepare_run_dir(f"canary-{label}")
    b.save_machine_info()
    try:
        return asyncio.run(run(label))
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        b.append_machine_info(f"host memory at end: {b.host_memory()}")
        print(f"Saved to {b.RUN_DIR}")


if __name__ == "__main__":
    sys.exit(main())
