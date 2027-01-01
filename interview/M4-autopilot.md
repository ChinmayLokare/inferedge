# M4: Autopilot (in progress)

> **One sentence (draft):** a LangGraph on-call agent plans hypotheses, investigates them in parallel through the MCP servers, has a judge check the evidence, tests a fix in staging, and opens a pull request for a human to review.

**Status:** ⏳ In progress (plan approved 2027-01-01, 11 steps, branches `m4-groundwork` to `m4-gate`). This doc is completed at the M4 gate; until then it logs problems as they happen.

## The running example 🏃

| What | Value at M4 |
|---|---|
| Request | "Pump pressure dropped below threshold" |
| Incident | `MAX_WAIT_MS` raised from 0 to 500 |
| M4's question | Can Autopilot find `config_regression`, prove `revert_config` fixes it in staging, and open the PR, without touching production? |

## Step 1: groundwork 🟡 (branch `m4-groundwork`)

🎯 **Goal:** fix what merging M3 revealed, and give the fix menu's `raise_memory_limit` a tool.

- **`make deploy` is now safe when Argo CD manages production:** it imports the images, writes the key Secret, re-applies the Argo CD Application from git and restarts the pods (the worker through its Rollout's `restartAt`). It uses Helm only when there's no Argo CD. Argo CD now treats those restart stamps as expected, not drift.
- **`set_memory_limit`** in k8s-mcp: staging's worker only, 512 to 2048 MiB. On the cluster it changed staging and refused 4,096 MiB and production.

✅ **Check:** why must `make deploy` not run Helm when Argo CD manages production? *(Two tools would own the same objects with different settings. Helm used the plain values, so it would turn the LLM and Jaeger on, and add a second worker next to the canary Rollout. Argo CD never deletes anything, so the extra worker would stay.)*

## ⭐ Problems we hit and how we fixed them

### Problem 1: production had silently stopped following git 🔌

- **What happened:** while merging M3, I found the live Argo CD Application tracking `m2-canary`, a branch used for M2's canary test and deleted after M2. Argo CD couldn't fetch it ("unable to resolve 'm2-canary'"), so production quietly ignored `main`. CLAUDE.md said the opposite.
- **The second trap:** the fix I had suggested, `make deploy`, ran Helm with the plain values next to Argo CD. On production that would have turned on the LLM and Jaeger, and created a second worker next to the Rollout.
- **Fix:** I did the safe parts by hand (images, key Secret, the Application re-applied from the repo), then made `make deploy` do exactly that. A CLAUDE.md gotcha says how to check what Argo CD follows.
- **Lesson:** a test that repoints a live system must put it back, and the check "is production following git?" belongs in the routine, not in memory.

## 📝 Q&A log (added when you ask about this milestone)

*(empty)*
