"""Measure inference time per batch size, for the adaptive batcher (M2 step 2).

Design.md section 7.4: the adaptive batcher needs "expected inference time
for the current batch size", from a table measured by the benchmark. This
script runs the worker's own EmbeddingModel inside the running compose
worker container (so it gets the container's CPU limit, 1.5 CPUs), times
encode() for batch sizes 1 to MAX_BATCH, and writes:

  bench/reports/<date>-<commit>-batchtable-r<n>/  summary.txt, machine.txt, table.json
  models/batch_table.yaml                          (with --write)

Each size is timed REPEATS times after WARMUP calls; the table keeps the
median and the p90. Texts are 6 to 12 words, like the benchmark's.

With --rerank it times the reranker instead: RerankModel.score(query,
passages) for 1 to MAX_BATCH passages (M2 step 6), to see whether batching
pays more for a heavier model (design open question 1). --write is for the
embedding table only.

Usage:
  BENCH_PLATFORM=compose .venv/Scripts/python bench/batch_table.py [--write | --rerank]
"""

import json
import subprocess
import sys

import benchmark as b

MAX_BATCH = 16
REPEATS = 30
WARMUP = 5

# Runs inside the worker container (cwd /app/worker), prints one JSON line.
PROBE = f"""
import json, statistics, time
from model import EmbeddingModel
m = EmbeddingModel()
words = "pump pressure dropped below threshold on line {{i}} near valve {{j}} today".split()
def texts(n, r):
    return [" ".join(words[: 6 + (k + r) % 6]).format(i=k, j=r) for k in range(n)]
out = {{"model": m.entry.name, "version": m.entry.version, "sizes": {{}}}}
for n in range(1, {MAX_BATCH} + 1):
    for w in range({WARMUP}):
        m.encode(texts(n, w))
    times = []
    for r in range({REPEATS}):
        t = time.perf_counter()
        m.encode(texts(n, r))
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    out["sizes"][n] = {{"median_ms": round(statistics.median(times), 2),
                        "p90_ms": round(times[int(0.9 * (len(times) - 1))], 2)}}
print(json.dumps(out))
"""


# The same timing loop for the reranker: one query, n passages.
RERANK_PROBE = (
    PROBE.replace("from model import EmbeddingModel", "from model import RerankModel")
    .replace("m = EmbeddingModel()", "m = RerankModel()")
    .replace("m.encode(texts(n, w))", "m.score('pump pressure dropped', texts(n, w))")
    .replace("m.encode(texts(n, r))", "m.score('pump pressure dropped', texts(n, r))")
)


def measure(probe: str = PROBE) -> dict:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "-w", "/app/worker", "worker", "python", "-c", probe],
        cwd=b.REPO_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"probe failed:\n{result.stderr[-2000:]}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def to_yaml(table: dict) -> str:
    lines = [
        "# Inference time per batch size for the adaptive batcher (design.md 7.4).",
        "# Measured by bench/batch_table.py inside the compose worker (1.5 CPUs);",
        "# re-measure on other hardware. Values in milliseconds.",
        "models:",
        f"  {table['model']}:",
        f'    version: "{table["version"]}"',
        "    batch_ms:   # batch size: [median, p90]",
    ]
    for size, t in table["sizes"].items():
        lines.append(f"      {size}: [{t['median_ms']}, {t['p90_ms']}]")
    return "\n".join(lines) + "\n"


def main(write: bool, rerank: bool = False) -> int:
    if b.PLATFORM != "compose":
        raise SystemExit("set BENCH_PLATFORM=compose (the probe runs in the compose worker)")
    if rerank and write:
        raise SystemExit("--write is for the embedding table only")
    b.prepare_run_dir("reranktable" if rerank else "batchtable")
    b.save_machine_info()
    table = measure(RERANK_PROBE if rerank else PROBE)
    (b.RUN_DIR / "table.json").write_text(
        json.dumps(table, indent=2), encoding="utf-8", newline="\n"
    )

    lines = [
        f"Batch table: {table['model']} {table['version']}, {REPEATS} timed calls per size",
        "",
        "| batch | median ms | p90 ms | median ms per item |",
        "|---|---|---|---|",
    ]
    for size, t in table["sizes"].items():
        lines.append(
            f"| {size} | {t['median_ms']} | {t['p90_ms']} | {t['median_ms'] / int(size):.2f} |"
        )
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    b.append_machine_info(f"host memory at end: {b.host_memory()}")
    print("\n".join(lines))

    if write:
        target = b.REPO_DIR / "models" / "batch_table.yaml"
        target.write_text(to_yaml(table), encoding="utf-8", newline="\n")
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--write" in sys.argv[1:], "--rerank" in sys.argv[1:]))
