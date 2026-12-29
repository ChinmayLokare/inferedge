# M1 step 8 (`m1-streams-jobs`): job kill test

**Change:** async jobs moved from a Redis list (`BLPOP`, no acknowledgement) to Redis Streams with a consumer group, acknowledgement after the result is written, an `XAUTOCLAIM` reaper and a dead-letter stream. Jobs run in the batcher's bulk lane. Commit `d45187f`.

**Test:** `bench/job_kill_test.py 10` on Docker Compose with `JOB_CLAIM_IDLE_MS=5000`. Each iteration submits 8 jobs of 32 texts, waits until one is running, kills the worker (`docker compose kill worker`), starts it again, and waits for every job to complete. Run folder: `2026-12-29-d45187f-jobkill-r1`.

```text
iteration 1: PASS: all 8 completed 12.3 s after the kill; attempts [2, 1, 1, 1, 1, 1, 1, 1]
iteration 2: PASS: all 8 completed 8.6 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 3: PASS: all 8 completed 7.7 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 4: PASS: all 8 completed 9.1 s after the kill; attempts [2, 1, 1, 1, 1, 1, 1, 1]
iteration 5: PASS: all 8 completed 10.9 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 6: PASS: all 8 completed 12.9 s after the kill; attempts [2, 1, 1, 1, 1, 1, 1, 1]
iteration 7: PASS: all 8 completed 7.7 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 8: PASS: all 8 completed 8.3 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 9: PASS: all 8 completed 6.7 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]
iteration 10: PASS: all 8 completed 8.2 s after the kill; attempts [1, 2, 1, 1, 1, 1, 1, 1]

passed 10 of 10
```

- **No job was lost** in 10 kills. v1 would have left the job being processed at "running" until its key expired.
- **Exactly one job per kill needed a second attempt**: the one in flight. The others were still on the stream and were read normally by the new worker.
- **Recovery took 6.7 to 12.9 s** after the kill: worker restart, then the 5 s reclaim time. With the default `JOB_CLAIM_IDLE_MS` of 30 s it would take about 25 s longer.

**Not benchmarked at 10/50/100 RPS:** step 8 doesn't change the interactive request path or the batch loop. The M1 gate benchmark covers the final build.
