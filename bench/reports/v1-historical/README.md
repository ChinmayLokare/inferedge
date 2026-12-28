# v1 historical results

The benchmark results from the v1 README, moved here unchanged.

- **No commit or hardware was recorded**, so these runs can't be reproduced or tied to a machine. The first run with both recorded is the M0 baseline in the next folder.
- **p50/p95/p99 cover successful requests only.** The failures that were left out are in `results.csv`:
  - 358 of 1000 at 50 RPS with no batching
  - 1607 of 2000 at 100 RPS with no batching
  - 1390 of 2000 at 100 RPS with batching
