"""Run one platform scenario against the local cluster (M4 step 10).

    .venv/Scripts/python evals/harness/run.py config-max-wait-500 [--minutes 25] [--rps N]

1. inject the fault; 2. send load to production through the ingress (the
bench tenant's key, synthetic texts); 3. record when an alert fires and
watch Autopilot (running in the cluster) handle the incident, by reading its
log; 4. always clean up (config back to git, self-heal on, KEDA un-paused).
Writes a JSON record to evals/results/ (git-ignored scratch until M5).

Exit codes: 0 Autopilot reached a result, 1 error, 2 no alert or no result in time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_mcp.loadgen import run_load  # noqa: E402
from bench_mcp.profile import Phase, Profile  # noqa: E402
from faults import REPO, Faults, load_scenario, real_kubectl  # noqa: E402

INGRESS = "http://localhost:8088"
RESULT = re.compile(r"incident (inc-[0-9a-f]+): status (\w+)(?: \((.*)\))?")


def bench_key() -> str:
    for line in (REPO / "secrets" / "api_keys.env").read_text(encoding="utf-8").splitlines():
        if line.startswith("INFEREDGE_API_KEY_BENCH="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("no bench key: run make api-keys")


def autopilot_log(since: str) -> str:
    r = real_kubectl(["logs", "-n", "autopilot", "deploy/autopilot", f"--since-time={since}"])
    return r.stdout


async def settle(faults: Faults, minutes: float = 8) -> list[str]:
    """After cleanup, production's worker may be mid-canary (a restored
    template is a new revision). The canary's analysis needs traffic, so send a
    light load until the Rollout is Healthy, retrying it if it aborted."""
    stop = asyncio.Event()

    async def stopped() -> bool:
        return stop.is_set()

    async def light_load() -> None:
        async with httpx.AsyncClient(timeout=10, headers={"Host": "inferedge.local"}) as c:
            await run_load(
                c,
                INGRESS,
                bench_key(),
                Profile(phases=[Phase(seconds=int(minutes * 60), rps=5)]),
                64,
                stopped,
            )

    task = asyncio.create_task(light_load())
    deadline, retried, status = time.time() + minutes * 60, 0, {}
    try:
        while time.time() < deadline:
            await asyncio.sleep(20)
            status = faults.rollout_status()
            if status["phase"] == "Healthy" and not status["abort"]:
                return []
            if status["abort"] and retried < 2:
                faults.retry_rollout()
                retried += 1
        return [f"production's worker rollout not Healthy after cleanup: {status}"]
    finally:
        stop.set()
        await task


async def scenario(name: str, minutes: float, rps: int | None) -> int:
    sc = load_scenario(name)
    faults = Faults()
    started = datetime.now(UTC)
    since = started.strftime("%Y-%m-%dT%H:%M:%SZ")
    record: dict = {"scenario": name, "started": since, "expected": sc["expected"], "events": []}
    stop = asyncio.Event()

    async def should_stop() -> bool:
        return stop.is_set()

    async def load() -> None:
        async with httpx.AsyncClient(timeout=10, headers={"Host": "inferedge.local"}) as c:
            phases = [Phase(seconds=int(minutes * 60), rps=int(rps or sc["load"]["rps"]))]
            await run_load(c, INGRESS, bench_key(), Profile(phases=phases), 512, should_stop)

    code = 2
    baseline = {a["labels"]["alertname"] for a in faults.firing_alerts()}
    record["already_firing"] = sorted(baseline)
    try:
        faults.inject(sc)
        record["events"].append({"t": time.time(), "what": "fault injected"})
        load_task = asyncio.create_task(load())
        deadline = time.time() + minutes * 60
        alert_at = None
        while time.time() < deadline:
            await asyncio.sleep(20)
            firing = [a for a in faults.firing_alerts() if a["labels"]["alertname"] not in baseline]
            if firing and alert_at is None:
                alert_at = time.time()
                record["events"].append(
                    {
                        "t": alert_at,
                        "what": "alert firing",
                        "alerts": [a["labels"]["alertname"] for a in firing],
                    }
                )
                names = [a["labels"]["alertname"] for a in firing]
                print(f"alert firing after {alert_at - started.timestamp():.0f} s: {names}")
            m = RESULT.search(autopilot_log(since))
            if m:
                record["events"].append(
                    {
                        "t": time.time(),
                        "what": "autopilot result",
                        "incident": m.group(1),
                        "status": m.group(2),
                        "reason": m.group(3),
                    }
                )
                print(f"autopilot: incident {m.group(1)} {m.group(2)} {m.group(3) or ''}")
                code = 0
                break
        stop.set()
        await load_task
    except Exception as exc:  # noqa: BLE001 - cleanup below no matter what
        record["events"].append({"t": time.time(), "what": f"error: {exc}"})
        print(f"error: {exc}")
        code = 1
    finally:
        stop.set()
        problems = faults.cleanup()
        problems += await settle(faults)
        record["cleanup_problems"] = problems
        record["kubectl"] = faults.log
        print("cleanup:", "ok" if not problems else problems)
    out = REPO / "evals" / "results"
    out.mkdir(exist_ok=True)
    (out / f"{since.replace(':', '')}-{name}.json").write_text(
        json.dumps(record, indent=1), encoding="utf-8"
    )
    return code


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("scenario")
    p.add_argument("--minutes", type=float, default=25)
    p.add_argument("--rps", type=int)
    a = p.parse_args()
    if (
        subprocess.run(
            ["kubectl", "config", "current-context"], capture_output=True, text=True
        ).stdout.strip()
        != "k3d-inferedge"
    ):
        print("refusing: kubectl context is not k3d-inferedge")
        return 1
    return asyncio.run(scenario(a.scenario, a.minutes, a.rps))


if __name__ == "__main__":
    raise SystemExit(main())
