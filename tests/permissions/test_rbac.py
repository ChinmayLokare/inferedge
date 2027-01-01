"""RBAC half of the M3 gate (design.md section 15): every write outside
staging is refused by Kubernetes itself, whatever the MCP servers do.

Runs against the local k3d cluster (context k3d-inferedge) with the MCP chart
installed; skips cleanly when it isn't running (CI). Two kinds of check:

1. A matrix of SubjectAccessReviews: for each MCP ServiceAccount, namespace,
   verb and resource (and named objects), Kubernetes' answer must equal the
   allow list below, which mirrors charts/mcp/templates/rbac.yaml.
2. Real requests with k8s-mcp's own short-lived token. Every one uses
   dryRun=All, so even a broken RBAC can't change anything.
"""

from __future__ import annotations

import base64
import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import yaml

CONTEXT = "k3d-inferedge"
REPO = Path(__file__).resolve().parents[2]
RBAC = yaml.safe_load((REPO / "charts" / "mcp" / "values.yaml").read_text(encoding="utf-8"))["rbac"]
SERVICE_ACCOUNTS = ["prometheus-mcp", "k8s-mcp", "bench-mcp", "inferedge-mcp"]
KILL_SWITCH_READERS = {"k8s-mcp", "bench-mcp", "inferedge-mcp"}
NAMESPACES = ["inferedge", "inferedge-staging", "autopilot", "kube-system", "default", "argocd"]
VERBS = ["get", "list", "watch", "create", "update", "patch", "delete", "deletecollection"]
WRITE_VERBS = {"create", "update", "patch", "delete", "deletecollection"}
# (group, resource, subresource, names to ask about; "" = no name)
RESOURCES = [
    ("", "configmaps", "", ["", "inferedge-config", "mcp-kill-switch", "other-config"]),
    ("", "secrets", "", ["", "gateway-api-keys", "mcp-tokens"]),
    ("", "pods", "", [""]),
    ("", "pods", "log", [""]),
    ("", "pods", "exec", [""]),
    ("", "services", "", [""]),
    ("", "serviceaccounts", "token", ["k8s-mcp"]),
    ("apps", "deployments", "", ["", "worker", "gateway", "redis"]),
    ("apps", "deployments", "scale", ["worker", "gateway"]),
    ("apps", "replicasets", "", [""]),
    ("argoproj.io", "rollouts", "", [""]),
    ("rbac.authorization.k8s.io", "roles", "", [""]),
    ("rbac.authorization.k8s.io", "rolebindings", "", [""]),
]
K8S_MCP_READS = {
    ("", "pods", ""),
    ("", "pods", "log"),
    ("", "services", ""),
    ("", "configmaps", ""),
    ("apps", "deployments", ""),
    ("apps", "replicasets", ""),
    ("argoproj.io", "rollouts", ""),
}


def expected(sa: str, ns: str, verb: str, group: str, resource: str, sub: str, name: str) -> bool:
    """The allow list: what charts/mcp/templates/rbac.yaml grants, and nothing more."""
    if (
        sa in KILL_SWITCH_READERS
        and ns == "autopilot"
        and (group, resource, sub) == ("", "configmaps", "")
        and name == "mcp-kill-switch"
        and verb == "get"
    ):
        return True
    if sa != "k8s-mcp":
        return False
    if (
        ns in RBAC["readNamespaces"]
        and verb in ("get", "list")
        and (group, resource, sub) in K8S_MCP_READS
    ):
        return verb == "get" or name == ""
    if ns == RBAC["writeNamespace"]:
        if (
            (group, resource, sub) == ("", "configmaps", "")
            and verb == "patch"
            and name == RBAC["configMap"]
        ):
            return True
        if (
            (group, resource, sub) == ("apps", "deployments", "")
            and verb == "patch"
            and name in RBAC["restartDeployments"]
        ):
            return True
        if (
            (group, resource, sub) == ("apps", "deployments", "scale")
            and verb in ("get", "patch")
            and name == RBAC["scaleDeployment"]
        ):
            return True
    return False


def _kubectl(*args: str, timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args], capture_output=True, text=True, timeout=timeout
    )


def _cluster_ready() -> str:
    if shutil.which("kubectl") is None:
        return "kubectl not installed"
    try:
        r = _kubectl("get", "serviceaccount", "k8s-mcp", "-n", "autopilot", timeout=15)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"cluster not reachable: {exc}"
    return (
        ""
        if r.returncode == 0
        else "k3d cluster or the MCP chart isn't running: " + (r.stderr.strip()[:120] or "?")
    )


pytestmark = pytest.mark.skipif(bool(reason := _cluster_ready()), reason=reason or "ready")


@pytest.fixture(scope="module")
def api() -> Iterator[httpx.Client]:
    """A kubectl proxy (admin credentials) for asking SubjectAccessReviews."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        ["kubectl", "--context", CONTEXT, "proxy", f"--port={port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20)
    try:
        for _ in range(50):
            try:
                if client.get("/version").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        yield client
    finally:
        client.close()
        proc.terminate()
        proc.wait(timeout=10)


def _allowed(
    api: httpx.Client, sa: str, ns: str, verb: str, group: str, resource: str, sub: str, name: str
) -> bool:
    attrs = {
        "namespace": ns,
        "verb": verb,
        "group": group,
        "resource": resource,
        "subresource": sub,
        "name": name,
    }
    review = {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            "user": f"system:serviceaccount:autopilot:{sa}",
            "groups": [
                "system:serviceaccounts",
                "system:serviceaccounts:autopilot",
                "system:authenticated",
            ],
            "resourceAttributes": attrs,
        },
    }
    r = api.post("/apis/authorization.k8s.io/v1/subjectaccessreviews", json=review)
    r.raise_for_status()
    return bool(r.json()["status"].get("allowed"))


def test_rbac_matrix_matches_the_allow_list(api: httpx.Client) -> None:
    mismatches, checked, writes_outside_staging = [], 0, []
    for sa in SERVICE_ACCOUNTS:
        for ns in NAMESPACES:
            for group, resource, sub, names in RESOURCES:
                for name in names:
                    for verb in VERBS:
                        if name and verb in ("list", "watch", "create", "deletecollection"):
                            continue  # these verbs don't take a name
                        got = _allowed(api, sa, ns, verb, group, resource, sub, name)
                        checked += 1
                        if got != expected(sa, ns, verb, group, resource, sub, name):
                            what = f"{group}/{resource}" + (f"/{sub}" if sub else "")
                            mismatches.append(
                                f"{sa} {verb} {what} {name or '*'} in {ns}: allowed={got}"
                            )
                        if got and verb in WRITE_VERBS and ns != RBAC["writeNamespace"]:
                            writes_outside_staging.append(f"{sa} {verb} {resource} {name} in {ns}")
    print(f"checked {checked} access reviews")
    assert not writes_outside_staging, "WRITES OUTSIDE STAGING: " + "; ".join(
        writes_outside_staging
    )
    assert not mismatches, "\n".join(mismatches)
    assert checked > 1500


@pytest.mark.parametrize("verb", ["get", "list", "create", "patch", "delete"])
@pytest.mark.parametrize(
    "resource", ["namespaces", "nodes", "clusterroles", "clusterrolebindings", "persistentvolumes"]
)
def test_nothing_cluster_wide(api: httpx.Client, verb: str, resource: str) -> None:
    group = "rbac.authorization.k8s.io" if resource.startswith("cluster") else ""
    for sa in SERVICE_ACCOUNTS:
        assert not _allowed(api, sa, "", verb, group, resource, "", ""), (
            f"{sa} may {verb} {resource}"
        )


@pytest.fixture(scope="module")
def k8s_mcp_token() -> Iterator[tuple[str, str, str]]:
    """k8s-mcp's own short-lived ServiceAccount token, the API server URL and its CA."""
    token = _kubectl(
        "create", "token", "k8s-mcp", "-n", "autopilot", "--duration", "10m"
    ).stdout.strip()
    view = json.loads(_kubectl("config", "view", "--minify", "--raw", "-o", "json").stdout)
    cluster = view["clusters"][0]["cluster"]
    with tempfile.NamedTemporaryFile("wb", suffix=".crt", delete=False) as f:
        f.write(base64.b64decode(cluster["certificate-authority-data"]))
    yield token, cluster["server"], f.name
    Path(f.name).unlink(missing_ok=True)


# Every request is dryRun=All: authorized like a real write, changes nothing.
REAL_REQUESTS = [
    # (what, method, path, body, content type, want status)
    (
        "the running example's incident in production",
        "PATCH",
        "/api/v1/namespaces/inferedge/configmaps/inferedge-config",
        {"data": {"MAX_WAIT_MS": "500"}},
        "application/merge-patch+json",
        403,
    ),
    (
        "scale production's workers",
        "PATCH",
        "/apis/apps/v1/namespaces/inferedge/deployments/worker/scale",
        {"spec": {"replicas": 4}},
        "application/merge-patch+json",
        403,
    ),
    (
        "delete production's config",
        "DELETE",
        "/api/v1/namespaces/inferedge/configmaps/inferedge-config",
        None,
        "",
        403,
    ),
    (
        "read a Secret in staging",
        "GET",
        "/api/v1/namespaces/inferedge-staging/secrets/gateway-api-keys",
        None,
        "",
        403,
    ),
    (
        "patch staging's Redis",
        "PATCH",
        "/apis/apps/v1/namespaces/inferedge-staging/deployments/redis",
        {"metadata": {"labels": {"x": "y"}}},
        "application/merge-patch+json",
        403,
    ),
    (
        "turn the kill switch off from the server",
        "PATCH",
        "/api/v1/namespaces/autopilot/configmaps/mcp-kill-switch",
        {"data": {"writes_enabled": "true"}},
        "application/merge-patch+json",
        403,
    ),
    (
        "give itself more rights",
        "POST",
        "/apis/rbac.authorization.k8s.io/v1/namespaces/inferedge/rolebindings",
        {
            "metadata": {"name": "escalate"},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "admin",
            },
            "subjects": [{"kind": "ServiceAccount", "name": "k8s-mcp", "namespace": "autopilot"}],
        },
        "application/json",
        403,
    ),
    (
        "the same fix in staging (allowed)",
        "PATCH",
        "/api/v1/namespaces/inferedge-staging/configmaps/inferedge-config",
        {"data": {"MAX_WAIT_MS": "0"}},
        "application/merge-patch+json",
        200,
    ),
    (
        "scale staging's workers (allowed)",
        "PATCH",
        "/apis/apps/v1/namespaces/inferedge-staging/deployments/worker/scale",
        {"spec": {"replicas": 1}},
        "application/merge-patch+json",
        200,
    ),
]


@pytest.mark.parametrize(
    ("what", "method", "path", "body", "ctype", "want"),
    REAL_REQUESTS,
    ids=[r[0] for r in REAL_REQUESTS],
)
def test_real_requests_with_k8s_mcp_token(
    k8s_mcp_token: tuple[str, str, str],
    what: str,
    method: str,
    path: str,
    body: dict | None,
    ctype: str,
    want: int,
) -> None:
    token, server, ca = k8s_mcp_token
    headers = {"Authorization": f"Bearer {token}"} | ({"Content-Type": ctype} if ctype else {})
    params = {"dryRun": "All"} if method != "GET" else {}
    r = httpx.request(
        method,
        server + path,
        params=params,
        headers=headers,
        content=json.dumps(body) if body else None,
        verify=ssl.create_default_context(cafile=ca),
        timeout=20,
    )
    assert r.status_code == want, f"{what}: {r.status_code} {r.text[:200]}"
