#!/usr/bin/env bash
# A/B benchmark on Docker Compose: alternate tagged image sets, 3 runs each.
#
#   bench/ab_compose.sh step6:<commit> step7:<commit> [more arms...]
#   ROUNDS=3 (default) sets the number of runs per arm.
#
# An arm may add settings and a label: tag:commit:NAME=VALUE[,NAME=VALUE]:label, e.g.
#   m2s2:e67e9e6:MAX_WAIT_MS=5:wait5
#   m2s3:abc1234:BATCH_POLICY=adaptive,MAX_WAIT_MS=20:adaptive
# The setting is passed to compose (worker and gateway) and the label goes
# into the run folder name (BENCH_LABEL).
#
# Each arm is <image tag>:<commit those images were built from>. The images
# must exist as inferedge-gateway:<tag> and inferedge-worker:<tag>. Runs go
# to bench/reports/<date>-<commit>-r<n>/ via bench/benchmark.py. Compose
# needs far less memory than Kubernetes on this laptop (M1 Problem 15).
# At the end the stack runs the last arm's images.
set -u
cd "$(dirname "$0")/.."
[ $# -ge 2 ] || { echo "usage: $0 tag:commit tag:commit [...]"; exit 2; }
ROUNDS=${ROUNDS:-3}
PY=.venv/Scripts/python
[ -x "$PY" ] || PY=.venv/bin/python
PORT=$(grep -E '^GATEWAY_PORT=' .env 2>/dev/null | cut -d= -f2)
export BENCH_PLATFORM=compose
export BENCH_TARGET_URL="http://localhost:${PORT:-8080}/v1/inference"
export BENCH_PROMETHEUS_URL="http://localhost:${PROMETHEUS_PORT:-9090}"

for round in $(seq 1 "$ROUNDS"); do
  for arm in "$@"; do
    IFS=: read -r tag commit setting label <<< "$arm"
    echo "=== round $round $tag ($commit) ${setting:-} $(date +%T)"
    envs=(IMAGE_TAG="$tag")
    if [ -n "${setting:-}" ]; then
      IFS=, read -r -a extra <<< "$setting"
      envs+=("${extra[@]}")
    fi
    env "${envs[@]}" docker compose up -d --force-recreate gateway worker >/dev/null 2>&1
    sleep 15
    env "${envs[@]}" BENCH_DEPLOYED_COMMIT="$commit" BENCH_LABEL="${label:-}" \
      "$PY" bench/benchmark.py > "bench/results/ab-$tag-${label:-x}-$round.log" 2>&1
    echo "exit=$? $(date +%T) $(grep -o 'reports[^ ]*-r[0-9]*' "bench/results/ab-$tag-${label:-x}-$round.log" | head -1)"
  done
done
