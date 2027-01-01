import asyncio
import csv
import datetime as dt
import json
import math
import os
import platform
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp

# ============================================================
# Configuration
# ============================================================

TARGET_URL = os.getenv(
    "BENCH_TARGET_URL",
    "http://inferedge.local/v1/inference",
)
# Needs: kubectl port-forward -n inferedge svc/prometheus 9091:9090
PROMETHEUS_URL = os.getenv(
    "BENCH_PROMETHEUS_URL",
    "http://localhost:9091",
)


def load_api_key(tenant: str = "bench") -> str:
    """The gateway API key (M3 step 2): INFEREDGE_API_KEY, else the tenant's
    line in secrets/api_keys.env (made by `make api-keys`)."""
    if key := os.getenv("INFEREDGE_API_KEY", "").strip():
        return key
    name = "INFEREDGE_API_KEY_" + tenant.upper().replace("-", "_") + "="
    env_file = Path(__file__).resolve().parents[1] / "secrets" / "api_keys.env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(name):
                return line[len(name) :].strip()
    return ""


API_KEY = load_api_key()
# Sent only to the gateway, never to Prometheus.
AUTH_HEADERS = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}

# Where the stack runs: "k8s" (local Docker Desktop cluster) or "compose"
# (docker-compose.yml). Compose has no Kubernetes control plane, so it needs
# far less memory on this laptop (M1 Problem 15). Set BENCH_TARGET_URL and
# BENCH_PROMETHEUS_URL to match, e.g. http://localhost:18080/v1/inference
# and http://localhost:9090. IMAGE_TAG picks which image tag compose runs.
PLATFORM = os.getenv("BENCH_PLATFORM", "k8s").strip()
if PLATFORM not in ("k8s", "compose"):
    raise SystemExit(f"BENCH_PLATFORM must be k8s or compose, got {PLATFORM!r}")

NAMESPACE = "inferedge"
WORKER_DEPLOYMENT = "worker"
CONFIGMAP = "inferedge-config"

# BENCH_RATES (e.g. "10") and BENCH_MODES (any of no_batching, batching,
# cache) run a subset, e.g. to bisect one setting across many builds. A
# subset is not a full benchmark: the summary only covers what ran.
RATES = [int(r) for r in os.getenv("BENCH_RATES", "10,50,100").split(",") if r.strip()]
ALL_MODES = ("no_batching", "batching", "cache")
MODES = [m.strip() for m in os.getenv("BENCH_MODES", ",".join(ALL_MODES)).split(",") if m.strip()]
if unknown := set(MODES) - set(ALL_MODES):
    raise SystemExit(f"BENCH_MODES: unknown {sorted(unknown)}; use {', '.join(ALL_MODES)}")

# Keep this relatively short for the portfolio benchmark.
TEST_DURATION_SECONDS = 20

# Give Prometheus enough time to scrape after each run.
PROMETHEUS_SETTLE_SECONDS = 6

REQUEST_TIMEOUT_SECONDS = 15

# Before each run, wait until the worker has finished any backlog
# left by the previous run (abandoned requests keep running after
# clients give up). Drained = this many probes in a row answer
# faster than DRAIN_PROBE_MAX_MS.
DRAIN_PROBE_MAX_MS = 200
DRAIN_CONSECUTIVE_OK = 3
DRAIN_TIMEOUT_SECONDS = 180

# For A/B runs: the commit whose images are deployed, when it isn't the
# harness's own checkout. Names the run folder; machine.txt records both.
DEPLOYED_COMMIT = os.getenv("BENCH_DEPLOYED_COMMIT", "").strip()

BENCH_DIR = Path(__file__).resolve().parent
REPO_DIR = BENCH_DIR.parent
REPORTS_DIR = BENCH_DIR / "reports"

# Set in main() once the commit is known:
# bench/reports/<date>-<commit>[-dirty]/
RUN_DIR = REPORTS_DIR
RESULTS_CSV = RUN_DIR / "results.csv"
SUMMARY_FILE = RUN_DIR / "summary.txt"
MACHINE_FILE = RUN_DIR / "machine.txt"


# ============================================================
# Models
# ============================================================


@dataclass
class RequestResult:
    latency_ms: float
    status: int
    cache_hit: bool
    error: str | None


@dataclass
class BenchmarkResult:
    mode: str
    target_rps: int
    duration_seconds: float
    total_requests: int
    successful_requests: int
    failed_requests: int
    achieved_rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    average_ms: float
    cache_hit_rate: float
    average_batch_size: float | None
    # Share of requests that did not return 200.
    error_rate: float = 0.0
    # p95 over every request, failures included at the latency
    # they failed after. p50/p95/p99 above cover successes only
    # (the v1 definition), which hides overload.
    p95_all_ms: float = 0.0
    # e.g. "502:358" or "ServerTimeoutError:12" (status 0 = no
    # HTTP response; the exception name is used instead).
    failures_by_kind: str = ""


# ============================================================
# Utility functions
# ============================================================


def run_command(
    command: list[str],
    capture_output: bool = True,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> str:
    print(f"\n> {' '.join(command)}")

    result = subprocess.run(
        command,
        capture_output=capture_output,
        text=True,
        check=False,
        env=env,
        cwd=cwd,
    )

    if result.returncode != 0:
        if result.stdout:
            print(result.stdout)

        if result.stderr:
            print(result.stderr)

        raise RuntimeError(
            f"Command failed with exit code {result.returncode}: {' '.join(command)}"
        )

    output = result.stdout.strip() if result.stdout else ""

    if output:
        print(output)

    return output


def percentile(
    values: list[float],
    percentile_value: float,
) -> float:
    if not values:
        return 0.0

    sorted_values = sorted(values)

    index = (len(sorted_values) - 1) * percentile_value / 100.0

    lower = math.floor(index)
    upper = math.ceil(index)

    if lower == upper:
        return sorted_values[lower]

    weight = index - lower

    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def print_result(result: BenchmarkResult):
    print("\n" + "=" * 70)
    print(f"{result.mode} | Target: {result.target_rps} RPS")
    print("=" * 70)

    print(f"Requests       : {result.total_requests}")
    print(f"Successful     : {result.successful_requests}")
    print(
        f"Failed         : "
        f"{result.failed_requests}"
        f" ({result.error_rate:.2%})"
        + (f" [{result.failures_by_kind}]" if result.failures_by_kind else "")
    )
    print(f"p95 incl. fails: {result.p95_all_ms:.2f} ms")
    print(f"Achieved RPS   : {result.achieved_rps:.2f}")
    print(f"Average latency: {result.average_ms:.2f} ms")
    print(f"p50 latency    : {result.p50_ms:.2f} ms")
    print(f"p95 latency    : {result.p95_ms:.2f} ms")
    print(f"p99 latency    : {result.p99_ms:.2f} ms")
    print(f"Cache hit rate : {result.cache_hit_rate:.2%}")

    if result.average_batch_size is not None:
        print(f"Avg batch size : {result.average_batch_size:.2f}")


# ============================================================
# Kubernetes management
# ============================================================

CONFIG_CHANGED = False


def compose(*args: str, env: dict[str, str] | None = None) -> None:
    """Run `docker compose <args>` in the repo, with extra environment."""
    run_command(["docker", "compose", *args], env={**os.environ, **(env or {})}, cwd=REPO_DIR)


def wait_for_compose_worker(timeout_seconds: int = 180) -> None:
    """Poll the worker's /healthz inside its container until the model is loaded."""
    check = (
        "import json,urllib.request;"
        "h=json.load(urllib.request.urlopen('http://localhost:8000/healthz',timeout=2));"
        "raise SystemExit(0 if h.get('model_loaded') else 1)"
    )
    end = time.time() + timeout_seconds
    while time.time() < end:
        result = subprocess.run(
            ["docker", "compose", "exec", "-T", "worker", "python", "-c", check],
            cwd=REPO_DIR,
            capture_output=True,
        )
        if result.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError(f"compose worker not healthy after {timeout_seconds} s")


def set_batching(enabled: bool):
    global CONFIG_CHANGED
    CONFIG_CHANGED = True
    value = "true" if enabled else "false"

    print(f"\n{'=' * 70}\nSetting BATCHING_ENABLED={value}\n{'=' * 70}")

    if PLATFORM == "compose":
        # Recreate only the worker with the new setting; shell env beats .env.
        compose(
            "up", "-d", "--no-deps", "--force-recreate", "worker", env={"BATCHING_ENABLED": value}
        )
        wait_for_compose_worker()
        print("Waiting for worker stabilization...")
        time.sleep(5)
        return

    patch = json.dumps(
        {
            "data": {
                "BATCHING_ENABLED": value,
            }
        }
    )

    run_command(
        [
            "kubectl",
            "patch",
            "configmap",
            CONFIGMAP,
            "-n",
            NAMESPACE,
            "--type",
            "merge",
            "-p",
            patch,
        ]
    )

    run_command(
        [
            "kubectl",
            "rollout",
            "restart",
            f"deployment/{WORKER_DEPLOYMENT}",
            "-n",
            NAMESPACE,
        ]
    )

    run_command(
        [
            "kubectl",
            "rollout",
            "status",
            f"deployment/{WORKER_DEPLOYMENT}",
            "-n",
            NAMESPACE,
            "--timeout=180s",
        ]
    )

    # Let readiness and Prometheus stabilize.
    print("Waiting for worker stabilization...")
    time.sleep(5)


def flush_redis():
    print("\nClearing Redis benchmark data...")

    if PLATFORM == "compose":
        compose("exec", "-T", "redis", "redis-cli", "FLUSHDB")
        return

    run_command(
        [
            "kubectl",
            "exec",
            "-n",
            NAMESPACE,
            "deployment/redis",
            "--",
            "redis-cli",
            "FLUSHDB",
        ]
    )


# ============================================================
# Prometheus
# ============================================================


async def prometheus_query(
    session: aiohttp.ClientSession,
    query: str,
) -> list[dict[str, Any]]:
    encoded_query = quote(query)

    url = f"{PROMETHEUS_URL}/api/v1/query?query={encoded_query}"

    try:
        async with session.get(url) as response:
            if response.status != 200:
                return []

            body = await response.json()

            if body.get("status") != "success":
                return []

            return body["data"]["result"]

    except Exception as exc:
        print(f"Prometheus query failed: {exc}")
        return []


async def get_metric_value(
    session: aiohttp.ClientSession,
    metric_name: str,
) -> float:
    result = await prometheus_query(
        session,
        metric_name,
    )

    if not result:
        return 0.0

    total = 0.0

    for item in result:
        try:
            total += float(item["value"][1])
        except (KeyError, ValueError, IndexError):
            pass

    return total


async def get_batch_metric_snapshot(
    session: aiohttp.ClientSession,
) -> tuple[float, float]:
    batch_sum = await get_metric_value(
        session,
        "inference_batch_size_sum",
    )

    batch_count = await get_metric_value(
        session,
        "inference_batch_size_count",
    )

    return batch_sum, batch_count


# ============================================================
# HTTP load generation
# ============================================================


async def send_request(
    session: aiohttp.ClientSession,
    text: str,
) -> RequestResult:
    start = time.perf_counter()

    try:
        async with session.post(
            TARGET_URL,
            json={"text": text},
            headers=AUTH_HEADERS,
        ) as response:
            latency_ms = (time.perf_counter() - start) * 1000

            if response.status != 200:
                body = await response.text()

                return RequestResult(
                    latency_ms=latency_ms,
                    status=response.status,
                    cache_hit=False,
                    error=body,
                )

            body = await response.json()

            return RequestResult(
                latency_ms=latency_ms,
                status=response.status,
                cache_hit=bool(body.get("cache_hit", False)),
                error=None,
            )

    except Exception as exc:
        latency_ms = (time.perf_counter() - start) * 1000

        return RequestResult(
            latency_ms=latency_ms,
            status=0,
            cache_hit=False,
            error=type(exc).__name__,
        )


def unique_text(
    mode: str,
    rate: int,
    index: int,
) -> str:
    return f"InferEdge benchmark {mode} rate-{rate} request-{index}-{time.time_ns()}"


async def wait_until_drained(
    session: aiohttp.ClientSession,
) -> None:
    """Block until the worker answers fresh requests quickly again."""
    start = time.perf_counter()
    ok_in_a_row = 0
    probe = 0

    while ok_in_a_row < DRAIN_CONSECUTIVE_OK:
        if time.perf_counter() - start > DRAIN_TIMEOUT_SECONDS:
            print(f"WARNING: worker not drained after {DRAIN_TIMEOUT_SECONDS} s; continuing anyway")
            return

        probe += 1
        result = await send_request(
            session,
            f"InferEdge drain probe {probe}-{time.time_ns()}",
        )

        if result.status == 200 and result.latency_ms < DRAIN_PROBE_MAX_MS:
            ok_in_a_row += 1
        else:
            ok_in_a_row = 0
            await asyncio.sleep(1)

    print(f"Worker drained after {time.perf_counter() - start:.1f} s ({probe} probes)")


async def warm_up(
    session: aiohttp.ClientSession,
    count: int = 10,
):
    print(f"Warming up with {count} requests...")

    tasks = [
        asyncio.create_task(
            send_request(
                session,
                (f"InferEdge warmup {index}-{time.time_ns()}"),
            )
        )
        for index in range(count)
    ]

    await asyncio.gather(*tasks)


async def run_open_loop_test(
    session: aiohttp.ClientSession,
    mode: str,
    target_rps: int,
) -> tuple[
    list[RequestResult],
    float,
]:
    """
    Generate open-loop traffic.

    Requests are scheduled according to the requested arrival
    rate rather than waiting for the previous request to finish.
    """

    interval = 1.0 / target_rps

    total_requests = int(target_rps * TEST_DURATION_SECONDS)

    tasks = []

    start = time.perf_counter()

    for index in range(total_requests):
        scheduled_time = start + index * interval

        now = time.perf_counter()

        wait = scheduled_time - now

        if wait > 0:
            await asyncio.sleep(wait)

        text = unique_text(
            mode,
            target_rps,
            index,
        )

        task = asyncio.create_task(
            send_request(
                session,
                text,
            )
        )

        tasks.append(task)

    results = await asyncio.gather(*tasks)

    elapsed = time.perf_counter() - start

    return results, elapsed


# ============================================================
# Cache workload
# ============================================================


async def run_cache_test(
    session: aiohttp.ClientSession,
    target_rps: int = 50,
) -> tuple[
    list[RequestResult],
    float,
]:
    """
    70% of requests come from 20 repeated strings.
    30% are unique.
    """

    repeated_texts = [(f"Industrial maintenance alert pattern {index}") for index in range(20)]

    interval = 1.0 / target_rps

    total_requests = int(target_rps * TEST_DURATION_SECONDS)

    tasks = []

    start = time.perf_counter()

    for index in range(total_requests):
        scheduled_time = start + index * interval

        now = time.perf_counter()

        wait = scheduled_time - now

        if wait > 0:
            await asyncio.sleep(wait)

        # 7 out of every 10 requests use repeated inputs.
        if index % 10 < 7:
            text = repeated_texts[index % len(repeated_texts)]
        else:
            text = f"Unique industrial cache test {index}-{time.time_ns()}"

        tasks.append(
            asyncio.create_task(
                send_request(
                    session,
                    text,
                )
            )
        )

    results = await asyncio.gather(*tasks)

    elapsed = time.perf_counter() - start

    return results, elapsed


# ============================================================
# Result processing
# ============================================================


def build_result(
    mode: str,
    target_rps: int,
    request_results: list[RequestResult],
    duration_seconds: float,
    average_batch_size: float | None,
) -> BenchmarkResult:
    successful = [item for item in request_results if item.status == 200]

    latencies = [item.latency_ms for item in successful]

    cache_hits = sum(1 for item in successful if item.cache_hit)

    total = len(request_results)
    success_count = len(successful)

    failed_count = total - success_count

    achieved_rps = success_count / duration_seconds if duration_seconds > 0 else 0

    average_latency = sum(latencies) / len(latencies) if latencies else 0

    cache_hit_rate = cache_hits / success_count if success_count else 0

    failure_kinds = Counter(
        str(item.status) if item.status else (item.error or "unknown")
        for item in request_results
        if item.status != 200
    )

    return BenchmarkResult(
        error_rate=(failed_count / total if total else 0.0),
        p95_all_ms=percentile(
            [item.latency_ms for item in request_results],
            95,
        ),
        failures_by_kind=";".join(f"{kind}:{count}" for kind, count in failure_kinds.most_common()),
        mode=mode,
        target_rps=target_rps,
        duration_seconds=duration_seconds,
        total_requests=total,
        successful_requests=success_count,
        failed_requests=failed_count,
        achieved_rps=achieved_rps,
        p50_ms=percentile(
            latencies,
            50,
        ),
        p95_ms=percentile(
            latencies,
            95,
        ),
        p99_ms=percentile(
            latencies,
            99,
        ),
        average_ms=average_latency,
        cache_hit_rate=cache_hit_rate,
        average_batch_size=average_batch_size,
    )


def save_csv(
    results: list[BenchmarkResult],
):
    BENCH_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    with RESULTS_CSV.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.writer(file, lineterminator="\n")

        writer.writerow(
            [
                "mode",
                "target_rps",
                "duration_seconds",
                "total_requests",
                "successful_requests",
                "failed_requests",
                "achieved_rps",
                "average_latency_ms",
                "p50_ms",
                "p95_ms",
                "p99_ms",
                "cache_hit_rate",
                "average_batch_size",
                "error_rate",
                "p95_all_ms",
                "failures_by_kind",
            ]
        )

        for result in results:
            writer.writerow(
                [
                    result.mode,
                    result.target_rps,
                    round(
                        result.duration_seconds,
                        3,
                    ),
                    result.total_requests,
                    result.successful_requests,
                    result.failed_requests,
                    round(
                        result.achieved_rps,
                        3,
                    ),
                    round(
                        result.average_ms,
                        3,
                    ),
                    round(
                        result.p50_ms,
                        3,
                    ),
                    round(
                        result.p95_ms,
                        3,
                    ),
                    round(
                        result.p99_ms,
                        3,
                    ),
                    round(
                        result.cache_hit_rate,
                        4,
                    ),
                    (
                        round(
                            result.average_batch_size,
                            3,
                        )
                        if result.average_batch_size is not None
                        else ""
                    ),
                    round(result.error_rate, 4),
                    round(result.p95_all_ms, 3),
                    result.failures_by_kind,
                ]
            )


def find_result(
    results: list[BenchmarkResult],
    mode: str,
    rate: int,
) -> BenchmarkResult | None:
    for result in results:
        if result.mode == mode and result.target_rps == rate:
            return result

    return None


def save_summary(
    results: list[BenchmarkResult],
):
    lines = [
        "InferEdge Benchmark Summary",
        "=" * 60,
        "p50/p95/p99 cover successful requests only (v1 definition).",
        "'incl. failures' counts every request at the latency it ended.",
        "",
    ]

    for rate in RATES:
        no_batch = find_result(
            results,
            "onnx_no_batching",
            rate,
        )

        batching = find_result(
            results,
            "onnx_dynamic_batching",
            rate,
        )

        if no_batch is None or batching is None:
            continue

        latency_change = 0.0

        if no_batch.p95_ms > 0:
            latency_change = (batching.p95_ms - no_batch.p95_ms) / no_batch.p95_ms * 100

        throughput_change = 0.0

        if no_batch.achieved_rps > 0:
            throughput_change = (
                (batching.achieved_rps - no_batch.achieved_rps) / no_batch.achieved_rps * 100
            )

        lines.extend(
            [
                f"{rate} RPS",
                "-" * 30,
                (f"No batching p95: {no_batch.p95_ms:.2f} ms"),
                (f"Batching p95: {batching.p95_ms:.2f} ms"),
                (f"p95 change: {latency_change:+.2f}%"),
                (f"No batching throughput: {no_batch.achieved_rps:.2f} RPS"),
                (f"Batching throughput: {batching.achieved_rps:.2f} RPS"),
                (f"Throughput change: {throughput_change:+.2f}%"),
                (f"Average batch size: {batching.average_batch_size or 0:.2f}"),
                (
                    "No batching error rate: "
                    f"{no_batch.error_rate:.2%} "
                    f"[{no_batch.failures_by_kind or 'none'}]"
                ),
                (
                    "Batching error rate: "
                    f"{batching.error_rate:.2%} "
                    f"[{batching.failures_by_kind or 'none'}]"
                ),
                (f"No batching p95 incl. failures: {no_batch.p95_all_ms:.2f} ms"),
                (f"Batching p95 incl. failures: {batching.p95_all_ms:.2f} ms"),
                "",
            ]
        )

    cache_results = [result for result in results if result.mode == "cache_heavy"]

    if cache_results:
        cache_result = cache_results[0]

        lines.extend(
            [
                "Cache workload",
                "-" * 30,
                (f"Cache hit rate: {cache_result.cache_hit_rate:.2%}"),
                (f"p50 latency: {cache_result.p50_ms:.2f} ms"),
                (f"p95 latency: {cache_result.p95_ms:.2f} ms"),
                (f"Achieved throughput: {cache_result.achieved_rps:.2f} RPS"),
                (f"Error rate: {cache_result.error_rate:.2%}"),
                "",
            ]
        )

    SUMMARY_FILE.write_text(
        "\n".join(lines),
        encoding="utf-8",
        newline="\n",
    )


# ============================================================
# Individual benchmark
# ============================================================


async def benchmark_configuration(
    session: aiohttp.ClientSession,
    mode: str,
    target_rps: int,
    batching: bool,
) -> BenchmarkResult:
    print(f"\nStarting {mode} @ {target_rps} RPS")

    await wait_until_drained(session)

    flush_redis()

    await warm_up(
        session,
        count=10,
    )

    # Clear warm-up cache entries.
    flush_redis()

    before_sum = 0.0
    before_count = 0.0

    if batching:
        (
            before_sum,
            before_count,
        ) = await get_batch_metric_snapshot(session)

    request_results, elapsed = await run_open_loop_test(
        session,
        mode,
        target_rps,
    )

    print("Waiting for Prometheus scrape...")

    await asyncio.sleep(PROMETHEUS_SETTLE_SECONDS)

    average_batch_size = None

    if batching:
        (
            after_sum,
            after_count,
        ) = await get_batch_metric_snapshot(session)

        delta_sum = after_sum - before_sum

        delta_count = after_count - before_count

        if delta_count > 0:
            average_batch_size = delta_sum / delta_count

    else:
        # No batching means each model execution
        # represents a single request.
        average_batch_size = 1.0

    result = build_result(
        mode=mode,
        target_rps=target_rps,
        request_results=request_results,
        duration_seconds=elapsed,
        average_batch_size=average_batch_size,
    )

    print_result(result)

    return result


# ============================================================
# Main benchmark
# ============================================================


def git_output(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=REPO_DIR,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:
        return "unknown"


def optional_output(command: list[str]) -> str:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
    except Exception:
        return "unknown"


def prepare_run_dir(label: str = "") -> None:
    """Point the output files at bench/reports/<date>-<commit>[-dirty][-label]-r<n>/."""
    global RUN_DIR, RESULTS_CSV, SUMMARY_FILE, MACHINE_FILE

    if DEPLOYED_COMMIT:
        name = f"{dt.date.today().isoformat()}-{DEPLOYED_COMMIT[:7]}"
    else:
        commit = git_output("rev-parse", "--short", "HEAD")
        dirty = git_output("status", "--porcelain", "--untracked-files=no")
        name = f"{dt.date.today().isoformat()}-{commit}"

        if dirty and dirty != "unknown":
            name += "-dirty"

    if label:
        name += f"-{label}"

    repeat = 1
    while (REPORTS_DIR / f"{name}-r{repeat}").exists():
        repeat += 1

    RUN_DIR = REPORTS_DIR / f"{name}-r{repeat}"
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_CSV = RUN_DIR / "results.csv"
    SUMMARY_FILE = RUN_DIR / "summary.txt"
    MACHINE_FILE = RUN_DIR / "machine.txt"


def host_memory() -> str:
    """Free host memory and paging rate. Low memory slows every run (M1 step 3)."""
    if sys.platform == "win32":
        return optional_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$m = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory; "
                '"$($m.AvailableMBytes) MB available, $($m.PagesPersec) pages/s"',
            ]
        )
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return f"{int(line.split()[1]) // 1024} MB available"
    except OSError:
        pass
    return "unknown"


def append_machine_info(line: str) -> None:
    with MACHINE_FILE.open("a", encoding="utf-8", newline="\n") as file:
        file.write(line + "\n")


def save_machine_info() -> None:
    """Record what the numbers were measured on."""
    cpu_name = platform.processor()
    ram = "unknown"

    if sys.platform == "win32":
        cpu_name = optional_output(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"]
        )
        ram = (
            optional_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "[math]::Round((Get-CimInstance Win32_ComputerSystem)"
                    ".TotalPhysicalMemory / 1GB, 1)",
                ]
            )
            + " GiB"
        )

    docker_vm = optional_output(
        [
            "docker",
            "info",
            "--format",
            "{{.NCPU}} CPUs, {{.MemTotal}} bytes memory, server {{.ServerVersion}}",
        ]
    )
    if PLATFORM == "compose":
        platform_line = "platform: docker compose (no Kubernetes)"
        config, worker_resources = compose_config()
    else:
        k8s_version = optional_output(["kubectl", "version", "-o", "json"])
        try:
            k8s_version = json.loads(k8s_version)["serverVersion"]["gitVersion"]
        except Exception:
            pass
        platform_line = (
            f"kubernetes: {k8s_version} (context "
            f"{optional_output(['kubectl', 'config', 'current-context'])})"
        )
        config = optional_output(
            ["kubectl", "get", "configmap", CONFIGMAP, "-n", NAMESPACE, "-o", "jsonpath={.data}"]
        )
        worker_resources = optional_output(
            [
                "kubectl",
                "get",
                "deployment",
                WORKER_DEPLOYMENT,
                "-n",
                NAMESPACE,
                "-o",
                "jsonpath={.spec.template.spec.containers[0].resources}",
            ]
        )

    lines = [
        f"date: {dt.datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"commit: {DEPLOYED_COMMIT or git_output('rev-parse', 'HEAD')}"
        + (" (deployed images; set by BENCH_DEPLOYED_COMMIT)" if DEPLOYED_COMMIT else ""),
        f"harness commit: {git_output('rev-parse', 'HEAD')}",
        f"branch: {git_output('rev-parse', '--abbrev-ref', 'HEAD')}",
        f"uncommitted changes to tracked files: "
        f"{'yes' if RUN_DIR.name.endswith('-dirty') else 'no'}",
        f"os: {platform.platform()}",
        f"cpu: {cpu_name}",
        f"logical cpus (host): {os.cpu_count()}",
        f"ram (host): {ram}",
        f"docker desktop vm: {docker_vm}",
        platform_line,
        f"python: {platform.python_version()}, aiohttp {aiohttp.__version__}",
        f"target: {TARGET_URL}",
        f"rates: {RATES}, modes: {MODES}, duration per run: {TEST_DURATION_SECONDS} s, "
        f"client timeout: {REQUEST_TIMEOUT_SECONDS} s",
        f"config at start: {config}",
        f"worker resources: {worker_resources}",
        f"host memory at start: {host_memory()}",
    ]

    MACHINE_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def compose_config() -> tuple[str, str]:
    """Gateway + worker environment and worker limits, as compose resolves them."""
    raw = optional_output(["docker", "compose", "config", "--format", "json"])
    try:
        services = json.loads(raw)["services"]
    except Exception:
        return raw, "unknown"
    env = {
        **services["gateway"].get("environment", {}),
        **services["worker"].get("environment", {}),
    }
    images = {name: services[name].get("image") for name in ("gateway", "worker")}
    limits = services["worker"].get("deploy", {}).get("resources", {}).get("limits", {})
    return json.dumps({"images": images, **env}, sort_keys=True), json.dumps(limits)


async def preflight(session: aiohttp.ClientSession) -> None:
    """Fail fast, with the fix, if the target or Prometheus is unreachable."""
    if not API_KEY:
        print("PRE-FLIGHT FAILED: no API key\n  Run: make api-keys (or set INFEREDGE_API_KEY)")
        raise SystemExit(1)
    health_url = TARGET_URL.rsplit("/v1/", 1)[0] + "/healthz"
    checks = [
        (
            health_url,
            "Is the stack up? docker compose ps"
            if PLATFORM == "compose"
            else "Is the stack deployed? kubectl get pods -n inferedge",
        ),
        (
            f"{PROMETHEUS_URL}/-/ready",
            "Is the compose prometheus service up? (default http://localhost:9090)"
            if PLATFORM == "compose"
            else "Start: kubectl port-forward -n inferedge svc/prometheus 9091:9090",
        ),
    ]

    for url, hint in checks:
        try:
            async with session.get(url) as response:
                if response.status == 200:
                    continue
                problem = f"HTTP {response.status}"
        except Exception as exc:
            problem = type(exc).__name__

        print(f"PRE-FLIGHT FAILED: {url} ({problem})\n  {hint}")
        raise SystemExit(1)


async def main():
    # BENCH_LABEL tells apart runs of one commit with different settings
    # (e.g. "wait5" for MAX_WAIT_MS=5); it goes into the run folder name.
    prepare_run_dir(os.getenv("BENCH_LABEL", "").strip())
    save_machine_info()

    print(
        "\n"
        "============================================================\n"
        " InferEdge Automated Benchmark\n"
        "============================================================"
    )

    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)

    connector = aiohttp.TCPConnector(
        limit=1000,
        force_close=False,
    )

    results: list[BenchmarkResult] = []

    async with aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
    ) as session:
        await preflight(session)

        # ----------------------------------------------------
        # Phase 1: ONNX without dynamic batching
        # ----------------------------------------------------

        for rate in RATES if "no_batching" in MODES else []:
            if not CONFIG_CHANGED:
                set_batching(False)
            result = await benchmark_configuration(
                session=session,
                mode="onnx_no_batching",
                target_rps=rate,
                batching=False,
            )

            results.append(result)

        # ----------------------------------------------------
        # Phase 2: ONNX with dynamic batching
        # ----------------------------------------------------

        if CONFIG_CHANGED and "batching" in MODES:
            set_batching(True)

        for rate in RATES if "batching" in MODES else []:
            result = await benchmark_configuration(
                session=session,
                mode="onnx_dynamic_batching",
                target_rps=rate,
                batching=True,
            )

            results.append(result)

        # ----------------------------------------------------
        # Phase 3: Redis cache workload
        # ----------------------------------------------------

        if "cache" in MODES:
            print(
                "\n"
                "============================================================\n"
                " Running Redis cache workload\n"
                "============================================================"
            )

            await wait_until_drained(session)

            flush_redis()

            request_results, elapsed = await run_cache_test(
                session,
                target_rps=50,
            )

            cache_result = build_result(
                mode="cache_heavy",
                target_rps=50,
                request_results=request_results,
                duration_seconds=elapsed,
                average_batch_size=None,
            )

            results.append(cache_result)

            print_result(cache_result)

    # --------------------------------------------------------
    # Save artifacts
    # --------------------------------------------------------

    save_csv(results)
    save_summary(results)
    append_machine_info(f"host memory at end: {host_memory()}")

    print("\n============================================================")
    print("Benchmark complete.")
    print(f"CSV     : {RESULTS_CSV}")
    print(f"Summary : {SUMMARY_FILE}")
    print("============================================================")


if __name__ == "__main__":
    try:
        asyncio.run(main())

    finally:
        # Always leave the project in the normal
        # production configuration.
        try:
            if CONFIG_CHANGED:
                print("\nRestoring BATCHING_ENABLED=true...")
                set_batching(True)

        except Exception as exc:
            print(f"WARNING: Failed to restore batching: {exc}")
