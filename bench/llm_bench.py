"""Small-LLM benchmark (M2 step 7, design.md section 7.7 and open question 2).

For each candidate in models/llm_candidates.yaml (or the names given), start
the pinned llama.cpp server image in Docker with the same limits the
platform would give it (2 CPUs, 1.5 GB, 2 threads, 8 slots), then send 1, 4
and 8 concurrent streaming chat requests, ROUNDS times each, and record:

- time to first token (client side, request start to first content chunk)
- tokens per second per stream (llama.cpp's own `predicted_per_second`)
- aggregate tokens per second (all streams' tokens / wall time)
- the container's memory after loading and at the end

One sample answer per model is saved for a quick read; nothing is judged by
an LLM. Writes bench/reports/<date>-<commit>-llm-r<n>/ with summary.txt,
results.json and machine.txt. Needs Docker; the compose stack can stay up.

Usage: .venv/Scripts/python bench/llm_bench.py [name ...]
"""

import asyncio
import json
import statistics
import subprocess
import sys
import time

import aiohttp
import benchmark as b
import yaml

IMAGE = (
    "ghcr.io/ggml-org/llama.cpp@sha256:"
    "f4f011fbe563d864a1cac994d9f12962c58ce6b2cc62eaf75da758a85e2fb6b2"  # 1.2.0-dev build 13741
)
PORT = 18090
CONCURRENCY = [1, 4, 8]
ROUNDS = 3
MAX_TOKENS = 128
PROMPT = (
    "An alert says: 'Pump pressure dropped below threshold'. In two short sentences, "
    "say what an operator should check first."
)
LLM_DIR = b.REPO_DIR / "models" / "llm"

# Every request gets a different first line, so llama.cpp's per-slot prompt
# cache can't skip the prompt: the first version of this benchmark repeated
# one prompt and measured 32 ms to first token, a cache hit (M2 Problem 4).
_request_number = 0


def unique_prompt() -> str:
    global _request_number
    _request_number += 1
    return f"Ticket {_request_number}. {PROMPT}"


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def memory_mb(container: str) -> float:
    raw = (
        docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container).split("/")[0].strip()
    )
    value = float(raw.rstrip("GiMBKk"))
    return value * 1024 if "GiB" in raw else value


async def wait_healthy(session: aiohttp.ClientSession, timeout: float = 180) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            async with session.get(f"http://localhost:{PORT}/health") as r:
                if r.status == 200:
                    return
        except aiohttp.ClientError:
            pass
        await asyncio.sleep(1)
    raise RuntimeError("llama.cpp server did not become healthy")


async def one_stream(session: aiohttp.ClientSession, extra: dict) -> dict:
    body = {
        "messages": [{"role": "user", "content": unique_prompt()}],
        "max_tokens": MAX_TOKENS,
        "stream": True,
        "temperature": 0,  # deterministic output for comparison
        **extra,
    }
    start = time.perf_counter()
    first = None
    text, timings = [], {}
    async with session.post(f"http://localhost:{PORT}/v1/chat/completions", json=body) as r:
        async for raw in r.content:
            line = raw.decode().strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[6:])
            delta = (chunk.get("choices") or [{}])[0].get("delta", {}).get("content")
            if delta:
                if first is None:
                    first = time.perf_counter()
                text.append(delta)
            if "timings" in chunk:
                timings = chunk["timings"]
    end = time.perf_counter()
    return {
        "ttft_ms": ((first or end) - start) * 1000,
        "tokens": timings.get("predicted_n", len(text)),
        "tokens_per_s": timings.get("predicted_per_second", 0.0),
        "wall_s": end - start,
        "text": "".join(text),
    }


async def bench_model(c: dict) -> dict:
    name = f"inferedge-llm-bench-{c['name']}"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    docker(
        "run",
        "-d",
        "--name",
        name,
        "--cpus",
        "2",
        "--memory",
        "1536m",
        "-p",
        f"{PORT}:8080",
        "-v",
        f"{LLM_DIR}:/models:ro",
        IMAGE,
        "-m",
        f"/models/{c['file']}",
        "--host",
        "0.0.0.0",
        "--port",
        "8080",
        "-t",
        "2",
        "-np",
        "8",
        "-c",
        "4096",
    )
    result: dict = {"name": c["name"], "file": c["file"], "levels": {}}
    try:
        timeout = aiohttp.ClientTimeout(total=300)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await wait_healthy(session)
            extra = c.get("extra", {})
            await one_stream(session, extra)  # warm up
            result["memory_loaded_mb"] = memory_mb(name)
            for n in CONCURRENCY:
                rounds = []
                for _ in range(ROUNDS):
                    t = time.perf_counter()
                    streams = await asyncio.gather(*(one_stream(session, extra) for _ in range(n)))
                    wall = time.perf_counter() - t
                    rounds.append(
                        {
                            "ttft_ms": statistics.median(s["ttft_ms"] for s in streams),
                            "per_stream_tps": statistics.median(s["tokens_per_s"] for s in streams),
                            "aggregate_tps": sum(s["tokens"] for s in streams) / wall,
                        }
                    )
                result["levels"][n] = rounds
            result["sample"] = (await one_stream(session, extra))["text"]
            result["memory_end_mb"] = memory_mb(name)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    return result


def fmt(values: list[float]) -> str:
    return f"{statistics.median(values):.1f} [{min(values):.1f} to {max(values):.1f}]"


async def main(names: list[str]) -> int:
    candidates = yaml.safe_load(
        (b.REPO_DIR / "models" / "llm_candidates.yaml").read_text(encoding="utf-8")
    )["candidates"]
    chosen = [c for c in candidates if not names or c["name"] in names]
    b.prepare_run_dir("llm")
    b.save_machine_info()
    results = []
    for c in chosen:
        print(f"== {c['name']}", flush=True)
        results.append(await bench_model(c))

    header = (
        "| model | streams | first token ms | tok/s per stream | tok/s total "
        "| memory MB loaded/end |"
    )
    lines = [
        f"LLM benchmark: llama.cpp {IMAGE.split('@')[1][:19]}..., 2 CPUs, 1.5 GB,",
        f"2 threads, 8 slots; {MAX_TOKENS} max tokens, temperature 0, {ROUNDS} rounds per level;",
        "median [min to max] over rounds.",
        "",
        header,
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        for n, rounds in r["levels"].items():
            ttft = fmt([x["ttft_ms"] for x in rounds])
            per_stream = fmt([x["per_stream_tps"] for x in rounds])
            total = fmt([x["aggregate_tps"] for x in rounds])
            memory = f"{r['memory_loaded_mb']:.0f} / {r['memory_end_mb']:.0f}"
            lines.append(f"| {r['name']} | {n} | {ttft} | {per_stream} | {total} | {memory} |")
    lines += ["", "Sample answers (prompt: " + PROMPT + "):", ""]
    lines += [f"- {r['name']}: {r['sample'].strip()!r}" for r in results]
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    (b.RUN_DIR / "results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8", newline="\n"
    )
    b.append_machine_info(f"host memory at end: {b.host_memory()}")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
