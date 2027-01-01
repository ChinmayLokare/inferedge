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

## ⭐ Problems we hit and how we fixed them

### Problem 1: an action could happen without an audit line 📝

- **What happened:** the first version of `Guard.Run` ran the tool, then wrote one audit line with the result. If the log file couldn't be written (disk full, volume gone), a write such as `scale` had already happened with no record.
- **Fix:** an allowed call now writes an `allowed` line **before** the tool runs, and a `done` line after. If the first line fails, the tool doesn't run. A test uses a writer that always fails and checks the tool never ran.
- **Lesson:** "every action is audited" must hold when the audit itself breaks, so the record comes first.

### Problem 2: a deliberately broken version that didn't compile 🔧

- **What happened:** to prove the tests can fail, each check is broken on purpose and the tests must go red. One of those breaks (skipping the "no audit, no action" rule) didn't compile, and a build failure looks like a red test run.
- **Fix:** redid the break so it compiled (`aerr != nil && false`); `TestUnwritableAuditLogBlocksTheCall` then failed as it should.
- **Lesson:** a mutation check only counts when the broken code builds and a named test fails.

## 📝 Q&A log (added when you ask about this milestone)

*(empty)*
