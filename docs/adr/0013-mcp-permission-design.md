# ADR-0013: How the MCP servers enforce permissions

**Status:** Accepted (2027-01-01, M3 steps 1 to 4)

## Context

- Design section 8.8 gives four MCP servers, role tokens, a kill switch and an audit log, and section 9 requires that no agent credential can write to `inferedge`. M3's gate: every write outside staging is refused by the server **and** by RBAC.
- The checks must be plain code with table tests (CLAUDE.md: no agent-framework imports in MCP permission checks), in both Go (prometheus-mcp, k8s-mcp) and Python (bench-mcp, inferedge-mcp).
- The laptop has 7.9 GB and is often short of memory, so the servers should be small.

## Decision

- **One permission table, two guards.** [mcp/permissions.yaml](../../mcp/permissions.yaml) maps each server's roles to tools and marks write tools. `mcp/go/guard` and `mcp/python/mcpguard` enforce it with the same order of checks, and both test suites run the same case table ([mcp/testdata/guard_cases.yaml](../../mcp/testdata/guard_cases.yaml)).
- **Tokens by hash** from a Secret; a request with no known token gets 401 before any MCP processing.
- **The kill switch fails closed.** A ConfigMap read through the API on every write call (a mounted volume can lag a minute); anything but `writes_enabled: "true"`, including a read error, refuses writes.
- **Audit before action.** An allowed call writes an `allowed` line before the tool runs and a `done` line after; if the first line can't be written, the tool doesn't run (M3 Problem 1).
- **Limits are refused, not trimmed.** A query over 6 h or a value outside its range is refused with a stable reason, so a caller never mistakes a trimmed answer for a full one.
- **Transport:** the official MCP SDKs (Go v1.9.1) over **stateless** Streamable HTTP with JSON responses. The servers keep no sessions; each call carries its token and `X-Incident-Id`.
- **k8s-mcp talks to the Kubernetes API with plain HTTP, not client-go:** seven endpoints (get and list of five kinds plus Rollouts, pod logs, merge and strategic-merge patches, the scale subresource). The image is 22.9 MB, and tests check the method and path of every request sent.
- **Writes take a `namespace` argument that defaults to `inferedge-staging`** and refuse anything else (`namespace_not_allowed`), so the server-level refusal can be tested explicitly. `limits.yaml` can't name `inferedge` as the write namespace (the server won't start).
- **`patch_config` restarts the Deployments that read the key** (pods read the ConfigMap only at start) by changing a pod-template annotation. `ADMISSION_LIMIT` is read by the gateway, so RBAC in step 8 allows patching the staging **gateway** Deployment as well as the worker; section 8.8 named only the worker.
- **A 403 from the API server is audited as a refusal** (`rbac_forbidden`), so the audit log shows which level refused.

## Consequences

- A new tool or fix needs a line in `permissions.yaml` and, for k8s-mcp, in `limits.yaml`, plus a shared guard case or a server test; the extensibility table in design section 21 still applies.
- `raise_memory_limit` and `rollback_model` (fix menu, section 8.6) had no k8s-mcp tool at first. M4 step 1 added `set_memory_limit` for `raise_memory_limit`; `rollback_model` still needs one, with RBAC, before Autopilot can propose it.
- Staging must not be managed by Argo CD with self-heal, or it would undo k8s-mcp's changes (M3 plan decision).
