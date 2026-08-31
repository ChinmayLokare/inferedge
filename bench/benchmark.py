import asyncio
import csv
import json
import math
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp


# ============================================================
# Configuration
# ============================================================

TARGET_URL = "http://inferedge.local/v1/inference"
PROMETHEUS_URL = "http://localhost:9091"

NAMESPACE = "inferedge"
WORKER_DEPLOYMENT = "worker"
CONFIGMAP = "inferedge-config"

RATES = [10, 50, 100]

# Keep this relatively short for the portfolio benchmark.
TEST_DURATION_SECONDS = 20

# Give Prometheus enough time to scrape after each run.
PROMETHEUS_SETTLE_SECONDS = 6

REQUEST_TIMEOUT_SECONDS = 15

BENCH_DIR = Path(__file__).resolve().parent
RESULTS_CSV = BENCH_DIR / "benchmark_results.csv"
SUMMARY_FILE = BENCH_DIR / "benchmark_summary.txt"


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


# ============================================================
# Utility functions
# ============================================================

def run_command(
    command: list[str],
    capture_output: bool = True,
) -> str:
    print(f"\n> {' '.join(command)}")

    result = subprocess.run(
        command,
        capture_output=capture_output,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        if result.stdout:
            print(result.stdout)

        if result.stderr:
            print(result.stderr)

        raise RuntimeError(
            f"Command failed with exit code "
            f"{result.returncode}: {' '.join(command)}"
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

    index = (
        (len(sorted_values) - 1)
        * percentile_value
        / 100.0
    )

    lower = math.floor(index)
    upper = math.ceil(index)

    if lower == upper:
        return sorted_values[lower]

    weight = index - lower

    return (
        sorted_values[lower] * (1 - weight)
        + sorted_values[upper] * weight
    )


def print_result(result: BenchmarkResult):
    print("\n" + "=" * 70)
    print(
        f"{result.mode} | Target: "
        f"{result.target_rps} RPS"
    )
    print("=" * 70)

    print(
        f"Requests       : "
        f"{result.total_requests}"
    )
    print(
        f"Successful     : "
        f"{result.successful_requests}"
    )
    print(
        f"Failed         : "
        f"{result.failed_requests}"
    )
    print(
        f"Achieved RPS   : "
        f"{result.achieved_rps:.2f}"
    )
    print(
        f"Average latency: "
        f"{result.average_ms:.2f} ms"
    )
    print(
        f"p50 latency    : "
        f"{result.p50_ms:.2f} ms"
    )
    print(
        f"p95 latency    : "
        f"{result.p95_ms:.2f} ms"
    )
    print(
        f"p99 latency    : "
        f"{result.p99_ms:.2f} ms"
    )
    print(
        f"Cache hit rate : "
        f"{result.cache_hit_rate:.2%}"
    )

    if result.average_batch_size is not None:
        print(
            f"Avg batch size : "
            f"{result.average_batch_size:.2f}"
        )


# ============================================================
# Kubernetes management
# ============================================================

def set_batching(enabled: bool):
    value = "true" if enabled else "false"

    print(
        f"\n{'=' * 70}\n"
        f"Setting BATCHING_ENABLED={value}\n"
        f"{'=' * 70}"
    )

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

    url = (
        f"{PROMETHEUS_URL}/api/v1/query"
        f"?query={encoded_query}"
    )

    try:
        async with session.get(url) as response:
            if response.status != 200:
                return []

            body = await response.json()

            if body.get("status") != "success":
                return []

            return body["data"]["result"]

    except Exception as exc:
        print(
            f"Prometheus query failed: {exc}"
        )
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
        ) as response:
            latency_ms = (
                time.perf_counter() - start
            ) * 1000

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
                cache_hit=bool(
                    body.get("cache_hit", False)
                ),
                error=None,
            )

    except Exception as exc:
        latency_ms = (
            time.perf_counter() - start
        ) * 1000

        return RequestResult(
            latency_ms=latency_ms,
            status=0,
            cache_hit=False,
            error=str(exc),
        )


def unique_text(
    mode: str,
    rate: int,
    index: int,
) -> str:
    return (
        f"InferEdge benchmark "
        f"{mode} rate-{rate} "
        f"request-{index}-{time.time_ns()}"
    )


async def warm_up(
    session: aiohttp.ClientSession,
    count: int = 10,
):
    print(f"Warming up with {count} requests...")

    tasks = [
        asyncio.create_task(
            send_request(
                session,
                (
                    f"InferEdge warmup "
                    f"{index}-{time.time_ns()}"
                ),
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

    total_requests = int(
        target_rps
        * TEST_DURATION_SECONDS
    )

    tasks = []

    start = time.perf_counter()

    for index in range(total_requests):
        scheduled_time = (
            start
            + index * interval
        )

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

    elapsed = (
        time.perf_counter() - start
    )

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

    repeated_texts = [
        (
            f"Industrial maintenance alert "
            f"pattern {index}"
        )
        for index in range(20)
    ]

    interval = 1.0 / target_rps

    total_requests = int(
        target_rps
        * TEST_DURATION_SECONDS
    )

    tasks = []

    start = time.perf_counter()

    for index in range(total_requests):
        scheduled_time = (
            start
            + index * interval
        )

        now = time.perf_counter()

        wait = scheduled_time - now

        if wait > 0:
            await asyncio.sleep(wait)

        # 7 out of every 10 requests use repeated inputs.
        if index % 10 < 7:
            text = repeated_texts[
                index % len(repeated_texts)
            ]
        else:
            text = (
                f"Unique industrial cache test "
                f"{index}-{time.time_ns()}"
            )

        tasks.append(
            asyncio.create_task(
                send_request(
                    session,
                    text,
                )
            )
        )

    results = await asyncio.gather(*tasks)

    elapsed = (
        time.perf_counter() - start
    )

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
    successful = [
        item
        for item in request_results
        if item.status == 200
    ]

    latencies = [
        item.latency_ms
        for item in successful
    ]

    cache_hits = sum(
        1
        for item in successful
        if item.cache_hit
    )

    total = len(request_results)
    success_count = len(successful)

    failed_count = (
        total - success_count
    )

    achieved_rps = (
        success_count / duration_seconds
        if duration_seconds > 0
        else 0
    )

    average_latency = (
        sum(latencies) / len(latencies)
        if latencies
        else 0
    )

    cache_hit_rate = (
        cache_hits / success_count
        if success_count
        else 0
    )

    return BenchmarkResult(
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
        writer = csv.writer(file)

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
                        if result.average_batch_size
                        is not None
                        else ""
                    ),
                ]
            )


def find_result(
    results: list[BenchmarkResult],
    mode: str,
    rate: int,
) -> BenchmarkResult | None:
    for result in results:
        if (
            result.mode == mode
            and result.target_rps == rate
        ):
            return result

    return None


def save_summary(
    results: list[BenchmarkResult],
):
    lines = [
        "InferEdge Benchmark Summary",
        "=" * 60,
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

        if (
            no_batch is None
            or batching is None
        ):
            continue

        latency_change = 0.0

        if no_batch.p95_ms > 0:
            latency_change = (
                (
                    batching.p95_ms
                    - no_batch.p95_ms
                )
                / no_batch.p95_ms
                * 100
            )

        throughput_change = 0.0

        if no_batch.achieved_rps > 0:
            throughput_change = (
                (
                    batching.achieved_rps
                    - no_batch.achieved_rps
                )
                / no_batch.achieved_rps
                * 100
            )

        lines.extend(
            [
                f"{rate} RPS",
                "-" * 30,
                (
                    "No batching p95: "
                    f"{no_batch.p95_ms:.2f} ms"
                ),
                (
                    "Batching p95: "
                    f"{batching.p95_ms:.2f} ms"
                ),
                (
                    "p95 change: "
                    f"{latency_change:+.2f}%"
                ),
                (
                    "No batching throughput: "
                    f"{no_batch.achieved_rps:.2f} RPS"
                ),
                (
                    "Batching throughput: "
                    f"{batching.achieved_rps:.2f} RPS"
                ),
                (
                    "Throughput change: "
                    f"{throughput_change:+.2f}%"
                ),
                (
                    "Average batch size: "
                    f"{batching.average_batch_size or 0:.2f}"
                ),
                "",
            ]
        )

    cache_results = [
        result
        for result in results
        if result.mode == "cache_heavy"
    ]

    if cache_results:
        cache_result = cache_results[0]

        lines.extend(
            [
                "Cache workload",
                "-" * 30,
                (
                    "Cache hit rate: "
                    f"{cache_result.cache_hit_rate:.2%}"
                ),
                (
                    "p50 latency: "
                    f"{cache_result.p50_ms:.2f} ms"
                ),
                (
                    "p95 latency: "
                    f"{cache_result.p95_ms:.2f} ms"
                ),
                (
                    "Achieved throughput: "
                    f"{cache_result.achieved_rps:.2f} RPS"
                ),
                "",
            ]
        )

    SUMMARY_FILE.write_text(
        "\n".join(lines),
        encoding="utf-8",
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
    print(
        f"\nStarting {mode} @ "
        f"{target_rps} RPS"
    )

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
        ) = await get_batch_metric_snapshot(
            session
        )

    request_results, elapsed = (
        await run_open_loop_test(
            session,
            mode,
            target_rps,
        )
    )

    print(
        "Waiting for Prometheus scrape..."
    )

    await asyncio.sleep(
        PROMETHEUS_SETTLE_SECONDS
    )

    average_batch_size = None

    if batching:
        (
            after_sum,
            after_count,
        ) = await get_batch_metric_snapshot(
            session
        )

        delta_sum = (
            after_sum - before_sum
        )

        delta_count = (
            after_count - before_count
        )

        if delta_count > 0:
            average_batch_size = (
                delta_sum / delta_count
            )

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

async def main():
    print(
        "\n"
        "============================================================\n"
        " InferEdge Automated Benchmark\n"
        "============================================================"
    )

    timeout = aiohttp.ClientTimeout(
        total=REQUEST_TIMEOUT_SECONDS
    )

    connector = aiohttp.TCPConnector(
        limit=1000,
        force_close=False,
    )

    results: list[BenchmarkResult] = []

    async with aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
    ) as session:

        # ----------------------------------------------------
        # Phase 1: ONNX without dynamic batching
        # ----------------------------------------------------

        set_batching(False)

        for rate in RATES:
            result = (
                await benchmark_configuration(
                    session=session,
                    mode="onnx_no_batching",
                    target_rps=rate,
                    batching=False,
                )
            )

            results.append(result)

        # ----------------------------------------------------
        # Phase 2: ONNX with dynamic batching
        # ----------------------------------------------------

        set_batching(True)

        for rate in RATES:
            result = (
                await benchmark_configuration(
                    session=session,
                    mode="onnx_dynamic_batching",
                    target_rps=rate,
                    batching=True,
                )
            )

            results.append(result)

        # ----------------------------------------------------
        # Phase 3: Redis cache workload
        # ----------------------------------------------------

        print(
            "\n"
            "============================================================\n"
            " Running Redis cache workload\n"
            "============================================================"
        )

        flush_redis()

        request_results, elapsed = (
            await run_cache_test(
                session,
                target_rps=50,
            )
        )

        cache_result = build_result(
            mode="cache_heavy",
            target_rps=50,
            request_results=request_results,
            duration_seconds=elapsed,
            average_batch_size=None,
        )

        results.append(
            cache_result
        )

        print_result(
            cache_result
        )

    # --------------------------------------------------------
    # Save artifacts
    # --------------------------------------------------------

    save_csv(results)
    save_summary(results)

    print(
        "\n"
        "============================================================"
    )
    print("Benchmark complete.")
    print(
        f"CSV     : {RESULTS_CSV}"
    )
    print(
        f"Summary : {SUMMARY_FILE}"
    )
    print(
        "============================================================"
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())

    finally:
        # Always leave the project in the normal
        # production configuration.
        print(
            "\nRestoring "
            "BATCHING_ENABLED=true..."
        )

        try:
            set_batching(True)

        except Exception as exc:
            print(
                "WARNING: Failed to restore batching: "
                f"{exc}"
            )