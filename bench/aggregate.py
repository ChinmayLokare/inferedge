"""Combine repeated benchmark runs into one table of medians and ranges.

Usage:
    python bench/aggregate.py bench/reports/2026-12-27-abc1234-r1 bench/reports/2026-12-27-abc1234-r2 ...
    python bench/aggregate.py --out bench/reports/baseline-v1.md <run dirs...>

Prints a Markdown table: median value, and [min-max] across runs.
Exit codes: 0 ok, 1 bad input.
"""

import argparse
import csv
import statistics
import sys
from pathlib import Path

COLUMNS = [
    ("p50_ms", "p50 ms", "{:.0f}"),
    ("p95_ms", "p95 ms (successes)", "{:.0f}"),
    ("p95_all_ms", "p95 ms (all)", "{:.0f}"),
    ("error_rate", "error rate", "{:.1%}"),
    ("achieved_rps", "achieved RPS", "{:.1f}"),
    ("average_batch_size", "avg batch", "{:.2f}"),
    ("cache_hit_rate", "cache hit rate", "{:.1%}"),
]


def load(run_dir: Path) -> list[dict[str, str]]:
    path = run_dir / "results.csv"
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def cell(values: list[float], fmt: str) -> str:
    if not values:
        return "n/a"
    median = fmt.format(statistics.median(values))
    if len(values) == 1:
        return median
    return f"{median} [{fmt.format(min(values))} to {fmt.format(max(values))}]"


def aggregate(run_dirs: list[Path]) -> str:
    groups: dict[tuple[str, int], dict[str, list[float]]] = {}

    for run_dir in run_dirs:
        for row in load(run_dir):
            key = (row["mode"], int(row["target_rps"]))
            group = groups.setdefault(key, {name: [] for name, _, _ in COLUMNS})
            for name, _, _ in COLUMNS:
                raw = row.get(name, "")
                if raw != "":
                    group[name].append(float(raw))

    header = "| mode | RPS | " + " | ".join(label for _, label, _ in COLUMNS) + " |"
    lines = [
        f"Runs: {', '.join(d.name for d in run_dirs)}",
        "Each cell: median [min to max] across runs.",
        "",
        header,
        "|" + "---|" * (len(COLUMNS) + 2),
    ]

    for (mode, rate), group in groups.items():
        cells = [cell(group[name], fmt) for name, _, fmt in COLUMNS]
        lines.append(f"| {mode} | {rate} | " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dirs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    missing = [d for d in args.run_dirs if not (d / "results.csv").is_file()]
    if missing:
        print(f"No results.csv in: {', '.join(map(str, missing))}", file=sys.stderr)
        return 1

    table = aggregate(args.run_dirs)
    print(table)

    if args.out:
        args.out.write_text(table, encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
