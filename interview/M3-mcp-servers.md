# M3: MCP servers (in progress)

> **One sentence (draft):** agents get tools through four MCP servers, and what each caller may do is enforced twice, by the servers' own checks and by Kubernetes RBAC, never by a prompt.

**Status:** ⏳ In progress (plan approved 2027-01-01, 10 steps, branches `m3-guard` to `m3-gate`). This doc is completed at the M3 gate; until then it logs problems as they happen.

## The running example 🏃

| What | Value at M3 |
|---|---|
| Request | "Pump pressure dropped below threshold" |
| Incident | `MAX_WAIT_MS` raised from 0 to 500 |
| M3's question | Who may change `MAX_WAIT_MS`? In staging, the `experiment` role through k8s-mcp, within the fix menu's range. In production, nobody: refused by k8s-mcp **and** by RBAC |

## Step 1: the shared permission checks 🟢 (branch `m3-guard`)

🎯 **Goal:** one place that decides "may this caller run this tool?", in both Go and Python, with the same answers.

- **The table:** [mcp/permissions.yaml](../mcp/permissions.yaml) says which role may call which tool on each server, and which tools are writes.
- **Tokens by hash:** each role presents a token; the server keeps only its SHA-256, loaded from a Kubernetes Secret.
- **The kill switch:** a ConfigMap. Write tools run only while it says `writes_enabled: "true"`; if it can't be read, writes are refused (fail closed).
- **The audit log:** one JSON line per decision, with incident ID, role, tool and arguments, never the token.
- **Same answers in Go and Python:** both test suites run one shared table, [mcp/testdata/guard_cases.yaml](../mcp/testdata/guard_cases.yaml) (19 cases).

✅ **Check:** why does "can't read the kill switch" refuse writes instead of allowing them? *(If an outage could turn the switch off by accident, the switch would fail exactly when you need it. Fail closed: a failure can lower what agents can do, never raise it.)*

## Step 2: API keys and rate limits in the gateway 🟡 (branch `m3-api-keys`)

🎯 **Goal:** the gateway knows who is calling, and no one caller can use up the platform. Until now, anyone who could reach it could use it.

- **API keys:** every `/v1/*` request sends `Authorization: Bearer <key>`. The gateway keeps only each key's SHA-256, mapped to a tenant. No key or a wrong key → `401`.
- **Where keys live:** `make api-keys` writes them to a git-ignored `secrets/` folder. Compose mounts the hashes; `make deploy` turns them into a Kubernetes Secret. The repo holds only each tenant's limits ([tenants.yaml](../charts/inferedge/files/tenants.yaml)).
- **Rate limits:** a token bucket per tenant, counted in texts, so one 64-text request costs 64. Over the limit → `429` with `Retry-After`.
- **One atomic step in Redis:** a Lua script refills and takes tokens using Redis's clock, so two gateways share one bucket and can't both spend the last token.
- **If Redis is slow or down, requests pass** (counted in `inferedge_ratelimit_errors_total`). Rate limits are for fairness; the key check is in memory and never fails open.
- **Cost:** none measurable. Before-and-after runs overlap in every row ([bench/reports/m3-step2-api-keys.md](../bench/reports/m3-step2-api-keys.md)).

✅ **Check:** why does a rate-limit failure let requests through, while an unreadable kill switch blocks writes? *(They protect different things. The kill switch stops agents changing things, so a failure must mean "no". Rate limits share capacity fairly between known callers, so a Redis hiccup shouldn't turn into an outage for everyone; authentication still applies.)*

## ⭐ Problems we hit and how we fixed them

### Problem 1: an action could happen without an audit line 📝

- **What happened:** the first version of `Guard.Run` ran the tool, then wrote one audit line with the result. If the log file couldn't be written (disk full, volume gone), a write such as `scale` had already happened with no record.
- **Fix:** an allowed call now writes an `allowed` line **before** the tool runs, and a `done` line after. If the first line fails, the tool doesn't run. A test uses a writer that always fails and checks the tool never ran.
- **Lesson:** "every action is audited" must hold when the audit itself breaks, so the record comes first.

### Problem 2: a deliberately broken version that didn't compile 🔧

- **What happened:** to prove the tests can fail, each check is broken on purpose and the tests must go red. One of those breaks (skipping the "no audit, no action" rule) didn't compile, and a build failure looks like a red test run.
- **Fix:** redid the break so it compiled (`aerr != nil && false`); `TestUnwritableAuditLogBlocksTheCall` then failed as it should.
- **Lesson:** a mutation check only counts when the broken code builds and a named test fails.

### Problem 3: the first request after a restart skipped its rate limit ⏱️

- **What happened:** during the step 2 benchmark, `inferedge_ratelimit_errors_total` reached 1 after gateway starts. The first check had to dial Redis and load the Lua script, and on a paging laptop that took longer than the 50 ms timeout, so that request passed unchecked.
- **Fix:** the gateway loads the script into Redis when it starts. Three restarts afterwards: 0 errors.
- **Lesson:** a fail-open path needs a counter. Without it, "sometimes the limit isn't applied" would have gone unnoticed.

### Problem 4: benchmarking while the laptop was paging 🐌

- **What happened:** free memory was 19 to 250 MB during the step 2 runs, with up to 23,000 pages/s. Windows' memory compression alone held 3.7 GB of other apps.
- **What I did:** stopped Jaeger for both arms, and relied on alternating runs (old, new, old, …), so both builds saw the same conditions. Every run's `machine.txt` records free memory, and the report says plainly that its absolute numbers aren't comparable with earlier reports.
- **Lesson:** alternating runs make a comparison fair even on a busy machine. They don't make its absolute numbers true.

## 📝 Q&A log (added when you ask about this milestone)

*(empty)*
