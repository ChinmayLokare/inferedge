"""Kill test for reliable jobs (M1 step 8): no job is lost when a worker dies.

Against the Docker Compose stack, each iteration:
  1. submits JOBS jobs of TEXTS_PER_JOB texts each to POST /v1/jobs,
  2. waits until one of them is running, then `docker compose kill worker`,
  3. starts the worker again,
  4. polls every job until all are completed (pass) or TIMEOUT passes (fail).

The restarted worker is a new consumer; the reaper takes over the dead
worker's pending messages after JOB_CLAIM_IDLE_MS. Run the stack with a
short idle time to keep iterations short, e.g.

    JOB_CLAIM_IDLE_MS=5000 docker compose up -d
    .venv/Scripts/python bench/job_kill_test.py 10

Writes bench/reports/<date>-<commit>-jobkill-r<n>/summary.txt and
machine.txt. Exit code 0 if every iteration passed, 1 otherwise.
"""

import json
import sys
import time
import urllib.request

import benchmark as b

GATEWAY = b.TARGET_URL.rsplit("/v1/", 1)[0]
JOBS = 8
TEXTS_PER_JOB = 32
TIMEOUT_SECONDS = 120


def post_json(url: str, body: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **b.AUTH_HEADERS},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers=b.AUTH_HEADERS)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def statuses(job_ids: list[str]) -> dict[str, str]:
    return {job_id: get_json(f"{GATEWAY}/v1/jobs/{job_id}")["status"] for job_id in job_ids}


def iteration(n: int) -> tuple[bool, str]:
    job_ids = [
        post_json(
            f"{GATEWAY}/v1/jobs",
            {
                "texts": [
                    f"kill test {n} job {j} text {t} {time.time_ns()}" for t in range(TEXTS_PER_JOB)
                ]
            },
        )["job_id"]
        for j in range(JOBS)
    ]

    start = time.time()
    while "running" not in statuses(job_ids).values():
        if time.time() - start > 30:
            return False, "no job started running within 30 s"
        time.sleep(0.05)

    b.compose("kill", "worker")
    killed_at = time.time()
    b.compose("start", "worker")
    b.wait_for_compose_worker()

    while time.time() - killed_at < TIMEOUT_SECONDS:
        current = statuses(job_ids)
        if all(s == "completed" for s in current.values()):
            attempts = [get_json(f"{GATEWAY}/v1/jobs/{j}")["attempts"] for j in job_ids]
            return True, (
                f"all {JOBS} completed {time.time() - killed_at:.1f} s after the kill; "
                f"attempts {attempts}"
            )
        if any(s == "dead" for s in current.values()):
            return False, f"a job went dead: {current}"
        time.sleep(1)
    return False, f"not all completed after {TIMEOUT_SECONDS} s: {statuses(job_ids)}"


def main(iterations: int) -> int:
    if b.PLATFORM != "compose":
        raise SystemExit("set BENCH_PLATFORM=compose (the test kills the compose worker)")
    b.prepare_run_dir("jobkill")
    b.save_machine_info()

    lines = [f"Job kill test: {iterations} iterations, {JOBS} jobs x {TEXTS_PER_JOB} texts", ""]
    passed = 0
    for n in range(1, iterations + 1):
        ok, detail = iteration(n)
        passed += ok
        line = f"iteration {n}: {'PASS' if ok else 'FAIL'}: {detail}"
        print(line, flush=True)
        lines.append(line)

    lines += ["", f"passed {passed} of {iterations}"]
    (b.RUN_DIR / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    b.append_machine_info(f"host memory at end: {b.host_memory()}")
    print(lines[-1])
    return 0 if passed == iterations else 1


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 10))
