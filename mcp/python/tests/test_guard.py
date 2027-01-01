"""Tests for mcpguard. test_shared_cases runs the same table as the Go guard."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from mcpguard import (
    MAX_AUDIT_ARGS_BYTES,
    REASON_UNKNOWN_TOKEN,
    AuditLog,
    Call,
    ConfigMapKillSwitch,
    Guard,
    Refusal,
    StaticKillSwitch,
    audit_args,
    hash_token,
    load_policy,
    parse_policy,
    parse_tokens,
)

MCP_DIR = Path(__file__).resolve().parents[2]
CASES = yaml.safe_load((MCP_DIR / "testdata" / "guard_cases.yaml").read_text(encoding="utf-8"))


def tokens_for(plain: dict[str, str]):
    return parse_tokens(yaml.safe_dump({hash_token(t): r for t, r in plain.items()}))


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["name"] for c in CASES["cases"]])
async def test_shared_cases(case: dict[str, str]) -> None:
    policy = load_policy(MCP_DIR / "permissions.yaml", case["server"])
    err = RuntimeError("configmap unreachable") if case["writes"] == "error" else None
    kill = StaticKillSwitch(enabled=case["writes"] == "enabled", error=err)
    log = io.StringIO()
    guard = Guard(policy, tokens_for(CASES["tokens"]), kill, AuditLog(log))
    ran = False

    async def tool(role: str) -> str:
        nonlocal ran
        ran = True
        return "ok"

    got = "allowed"
    try:
        await guard.run(Call(token=case["token"], tool=case["tool"], args={"x": 1}), tool)
    except Refusal as ref:
        got = ref.reason
    assert got == case["want"]
    assert ran == (case["want"] == "allowed")
    if case["token"]:
        assert case["token"] not in log.getvalue(), "audit log contains the caller's token"


def _guard(stream: Any, enabled: bool = True) -> Guard:
    policy = parse_policy(
        "servers: {k8s-mcp: {roles: {experiment: [get, scale]}, writes: [scale]}}", "k8s-mcp"
    )
    return Guard(
        policy, tokens_for({"tok-exp": "experiment"}), StaticKillSwitch(enabled), AuditLog(stream)
    )


@pytest.mark.parametrize(
    ("token", "fn_error", "decisions", "result", "reason"),
    [
        ("wrong", None, ["refused"], None, REASON_UNKNOWN_TOKEN),
        ("tok-exp", None, ["allowed", "done"], "ok", None),
        ("tok-exp", RuntimeError("boom"), ["allowed", "done"], "error", None),
        (
            "tok-exp",
            Refusal("namespace_not_allowed", "inferedge"),
            ["allowed", "refused"],
            None,
            "namespace_not_allowed",
        ),
    ],
    ids=[
        "refused call one line",
        "allowed call before and after",
        "tool error recorded",
        "tool refusal recorded",
    ],
)
async def test_audit_lines_per_outcome(token, fn_error, decisions, result, reason) -> None:
    log = io.StringIO()

    async def tool(role: str) -> None:
        if fn_error is not None:
            raise fn_error

    with pytest.raises(Exception) if (fn_error or token == "wrong") else _nullcontext():
        await _guard(log).run(
            Call(token=token, tool="scale", incident_id="inc-1", args={"replicas": 2}), tool
        )
    lines = [json.loads(line) for line in log.getvalue().splitlines()]
    assert [ln["decision"] for ln in lines] == decisions
    for ln in lines:
        assert (ln["incident_id"], ln["tool"], ln["server"]) == ("inc-1", "scale", "k8s-mcp")
    assert lines[-1].get("result") == result
    assert lines[-1].get("reason") == reason
    assert '"replicas":2' in lines[-1]["args"]


class _nullcontext:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> bool:
        return False


class _BrokenStream(io.StringIO):
    def write(self, s: str) -> int:
        raise OSError("disk full")


async def test_unwritable_audit_log_blocks_the_call() -> None:
    ran = False

    async def tool(role: str) -> None:
        nonlocal ran
        ran = True

    with pytest.raises(RuntimeError, match="call not run"):
        await _guard(_BrokenStream()).run(Call(token="tok-exp", tool="scale"), tool)
    assert not ran


def test_audit_args_truncated_and_sorted() -> None:
    got = audit_args({"text": "a" * 5000})
    assert got.endswith("<truncated>") and len(got) <= MAX_AUDIT_ARGS_BYTES + 20
    assert audit_args({"b": 1, "a": 2}) == '{"a":2,"b":1}'  # same form as Go's encoding/json


@pytest.mark.parametrize(
    ("text", "server"),
    [
        ("servers: {a: {roles: {r: [x]}}}", "b"),
        ("servers: {a: {roles: {r: [x]}, writes: [y]}}", "a"),
    ],
    ids=["unknown server", "write tool granted to nobody"],
)
def test_parse_policy_errors(text: str, server: str) -> None:
    with pytest.raises(ValueError):
        parse_policy(text, server)


@pytest.mark.parametrize(
    "text", ["{abc: worker}", "{" + "z" * 64 + ": worker}", "{" + hash_token("x") + ": ''}"]
)
def test_parse_tokens_rejects_bad_hashes(text: str) -> None:
    with pytest.raises(ValueError):
        parse_tokens(text)


@pytest.mark.parametrize(
    ("status", "body", "want"),
    [
        (200, {"data": {"writes_enabled": "true"}}, True),
        (200, {"data": {"writes_enabled": "false"}}, False),
        (200, {"data": {"writes_enabled": "yes"}}, False),
        (200, {"data": {}}, False),
        (404, {}, None),
        (403, {}, None),
    ],
    ids=["enabled", "disabled", "other value", "missing key", "missing configmap", "forbidden"],
)
async def test_configmap_kill_switch(
    tmp_path: Path, status: int, body: dict, want: bool | None
) -> None:
    (tmp_path / "token").write_text("sa-token\n", encoding="utf-8")

    def handler(req: httpx.Request) -> httpx.Response:
        if (
            req.headers.get("Authorization") != "Bearer sa-token"
            or req.url.path != "/api/v1/namespaces/autopilot/configmaps/mcp-kill-switch"
        ):
            return httpx.Response(401)
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ks = ConfigMapKillSwitch(
            client,
            "autopilot",
            "mcp-kill-switch",
            token_path=tmp_path / "token",
            base_url="https://k8s.test",
        )
        if want is None:
            with pytest.raises(RuntimeError):
                await ks.writes_enabled()
        else:
            assert await ks.writes_enabled() is want
