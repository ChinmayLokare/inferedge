# M1 step 6 (`m1-capacity-admission`): capacity and admission

## 1. Capacity: rate sweeps on step 5 (`6a03492`)

`bench/sweep.py` sends one new text per request to `POST /v1/embed` (deadline 30 s, so the deadline doesn't decide the answer) at 10 to 60 RPS, 20 s per rate, after a warm-up and a drain wait. **Capacity** is the succeeded/s at the highest rate where that rate and every lower one have at least 95% succeeding and a p95 of at most 200 ms (the admission latency target).

| Sweep | Capacity (RPS) | Peak succeeded/s | Free memory start → end |
|---|---|---|---|
| r1 | 19.9 (offered 20; 25 RPS p95 214 ms) | 53.1 | 446 → 141 MB |
| r2 | 15.0 (offered 15; 20 RPS p95 350 ms) | 44.9 | 594 → 21 MB |
| r3 | 24.9 (offered 25; 30 RPS p95 1,625 ms) | 49.3 | 139 → 321 MB |
| **median** | **19.9** | 49.3 | |

Full tables: `2026-12-28-6a03492-sweep-r1..r3/summary.txt`.

- **The host was short of memory during all three** (down to 21 MB free, heavy paging), and single rates jump between about 200 ms and several seconds from one sweep to the next. The capacity is therefore a conservative, noisy estimate; it is one config value (`INTERACTIVE_CAPACITY_RPS`) and is re-derived when the machine is quieter.
- **The worker can push about 45 to 53 RPS through** when latency doesn't matter, but not while keeping p95 under 200 ms.
- **Discarded: `2026-12-28-d004156-sweep-r1`**, the first sweep. It had no warm-up (10 RPS p95 346 ms) and an older rule that picked 45 RPS after 35 and 40 had failed.

**Admission limit** (Little's law): `ceil(19.9 RPS x 0.2 s) = 4` texts in flight to the worker.

## 2. Before and after (A/B)

Pending: held until the host has enough free memory for a fair run (M1 Problem 13).
