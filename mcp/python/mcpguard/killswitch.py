"""The kill switch: write tools run only while a ConfigMap says so (design.md 9).

Any error means writes are off: the guard fails closed.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class KillSwitch(Protocol):
    async def writes_enabled(self) -> bool:
        """True if writes may run. Raises if the switch can't be read."""
        ...


@dataclass
class StaticKillSwitch:
    """A fixed answer, for tests and local stdio use."""

    enabled: bool
    error: Exception | None = None

    async def writes_enabled(self) -> bool:
        if self.error is not None:
            raise self.error
        return self.enabled


@dataclass
class ConfigMapKillSwitch:
    """Reads the ConfigMap through the Kubernetes API on every call, so a flip
    takes effect at once (a mounted volume can lag a minute). Writes are on
    only if data.writes_enabled is exactly "true"."""

    client: httpx.AsyncClient
    namespace: str
    name: str
    token_path: Path = SA_DIR / "token"
    base_url: str = "https://kubernetes.default.svc"

    @classmethod
    def in_cluster(cls, namespace: str, name: str) -> ConfigMapKillSwitch:
        client = httpx.AsyncClient(
            verify=ssl.create_default_context(cafile=str(SA_DIR / "ca.crt")), timeout=2.0
        )
        return cls(client=client, namespace=namespace, name=name)

    async def writes_enabled(self) -> bool:
        token = self.token_path.read_text(encoding="utf-8").strip()  # re-read: it rotates
        url = f"{self.base_url}/api/v1/namespaces/{self.namespace}/configmaps/{self.name}"
        resp = await self.client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            raise RuntimeError(
                f"kill switch: ConfigMap {self.namespace}/{self.name} returned {resp.status_code}"
            )
        data = resp.json().get("data") or {}
        return data.get("writes_enabled") == "true"
