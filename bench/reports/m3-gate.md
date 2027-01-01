# M3 gate: every write outside staging is refused, by the servers and by RBAC

**Gate (design.md section 15):** "tests show every write outside staging is
refused at both the server and RBAC level."

**Result: met.** `make test-permissions` passed on 2027-01-01 against the
local k3d cluster (production on Argo CD from `main`, staging from
`make staging`, the MCP servers from `make mcp-deploy` with RBAC and
NetworkPolicies). Raw output:
[2027-01-01-m3-gate/test-permissions.txt](2027-01-01-m3-gate/test-permissions.txt)
(exit code 0). Free host memory at the start: 157 MB, so the laptop was
paging; these are pass/fail checks, not timings.

## Server level (no cluster needed; also in CI)

| Check | What it shows |
|---|---|
| `TestSharedCases` (Go) and `test_shared_cases` (Python), 19 cases each | Both guards give the same answers: unknown tokens, tools outside a role, writes with the kill switch off or unreadable, all refused |
| `TestNoWriteOutsideStaging` | `patch_config` and `scale` against 9 namespaces (including `inferedge-staging/../inferedge`, `INFEREDGE-STAGING`, `inferedge-staging `) are refused with `namespace_not_allowed`, and the fake API sees **no write request outside staging** |
| `TestPatchConfig`, `TestScaleRange` | Only allowlisted keys, values inside their ranges (as plain integers), replicas 1 to 4 |
| `TestParseLimitsGuardsTheBoundary` | k8s-mcp won't start with a `limits.yaml` that writes to `inferedge`, can read Secrets or names an unknown kind |
| `TestRBACMatchesLimits` | The chart's RBAC values equal k8s-mcp's limits, so the two locks guard the same door |
| `TestRBACForbiddenIsARefusal` | A 403 from the API server is audited as the refusal `rbac_forbidden` |
| `TestOverMCP` | Through real MCP over HTTP: `worker` can't patch, the kill switch stops writes, a production patch is refused and audited |

## RBAC level (live cluster)

| Check | Result |
|---|---|
| SubjectAccessReviews: 4 ServiceAccounts × 6 namespaces × 8 verbs × 13 resources and named objects | **3,168 reviews, all equal to the allow list**; no write allowed outside `inferedge-staging` |
| Cluster-wide rights (namespaces, nodes, cluster roles and bindings, persistent volumes) | none, for every ServiceAccount (25 checks) |
| Real requests with k8s-mcp's own short-lived token, all `dryRun=All` | **403:** the running example's incident in production (`MAX_WAIT_MS=500`), scaling production's workers, deleting production's config, reading a Secret, patching staging's Redis, changing the kill switch, creating a RoleBinding to `admin`. **200:** the same fix and scale in staging |

## End to end, through the deployed servers

| Check | Result |
|---|---|
| k8s-mcp asked to patch production's `MAX_WAIT_MS` and to scale production | refused `namespace_not_allowed`; production's value unchanged |
| The same kind of write in staging | allowed; audit log lines under the run's incident ID: refused, refused, done |
| Kill switch off (as `make mcp-kill` does) | `patch_config`, `scale` (k8s-mcp), `run` (bench-mcp), `submit_job` (inferedge-mcp): all `refused: writes_disabled`; reads (`get`, `query`) still work; writes switched back on afterwards |
| NetworkPolicies | 15 paths: MCP servers reachable only from `autopilot`; workers only from the gateway; bench-mcp only to staging's gateway; each server only to what it calls |

## Limits of this gate

- **Production's NetworkPolicies and API-key Secret** arrive when M3 is merged and Argo CD syncs `main`; the policies were tested on staging, which renders the same templates.
- **`raise_memory_limit` and `rollback_model`** (fix menu) have no tool yet (ADR-0013).
- **The `experiment` token is a shared secret.** Anyone holding it can make staging changes through k8s-mcp, within the menus; it can never reach production.
