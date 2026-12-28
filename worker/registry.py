"""Read models/registry.yaml and check model artifacts against it.

Plain functions with no framework imports, so they are easy to test."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

CHUNK_BYTES = 1 << 20


SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# Text normalization rules for cache keys. The gateway has the same table
# (gateway/cache.go `normalizers`); add a rule to both or the cache skips it.
NORMALIZATIONS = frozenset({"lowercase_collapse_whitespace", "collapse_whitespace"})


def _checksum(value: object, where: str) -> str:
    # YAML turns an unquoted all-digit checksum into an int, so insist on text.
    if not isinstance(value, str) or not SHA256_HEX.fullmatch(value):
        raise RegistryError(f"{where}: sha256 must be a quoted 64-character hex string")
    return value


def _normalization(value: object, name: str) -> str:
    if value not in NORMALIZATIONS:
        raise RegistryError(
            f"{name}: normalization must be one of {sorted(NORMALIZATIONS)}, got {value!r}"
        )
    return str(value)


class RegistryError(Exception):
    """The registry is missing, malformed, or doesn't match the artifacts."""


@dataclass(frozen=True)
class ModelEntry:
    name: str
    version: str
    task: str
    dim: int
    normalization: str
    onnx_path: Path
    onnx_sha256: str
    onnx_data_path: Path
    onnx_data_sha256: str
    tokenizer_dir: Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def load_entry(registry_path: Path, name: str, root: Path) -> ModelEntry:
    """Return the entry called `name`; artifact paths are resolved against `root`."""
    try:
        data = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RegistryError(f"registry not found: {registry_path}") from exc

    for raw in (data or {}).get("models", []):
        if raw.get("name") != name:
            continue
        try:
            artifacts = raw["artifacts"]
            return ModelEntry(
                name=raw["name"],
                version=str(raw["version"]),
                task=raw["task"],
                dim=int(raw["dim"]),
                normalization=_normalization(raw["normalization"], name),
                onnx_path=root / artifacts["onnx"]["path"],
                onnx_sha256=_checksum(artifacts["onnx"]["sha256"], f"{name}.onnx"),
                onnx_data_path=root / artifacts["onnx_data"]["path"],
                onnx_data_sha256=_checksum(artifacts["onnx_data"]["sha256"], f"{name}.onnx_data"),
                tokenizer_dir=root / artifacts["tokenizer_dir"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistryError(f"registry entry {name!r} is malformed: {exc}") from exc

    raise RegistryError(f"model {name!r} not in {registry_path}")


def verify_artifacts(entry: ModelEntry) -> None:
    """Fail closed: raise unless every artifact exists and matches its checksum."""
    checks = [
        (entry.onnx_path, entry.onnx_sha256),
        (entry.onnx_data_path, entry.onnx_data_sha256),
    ]
    for path, expected in checks:
        if not path.is_file():
            raise RegistryError(f"missing artifact {path}; run `make model`")
        actual = sha256_file(path)
        if actual != expected:
            raise RegistryError(
                f"checksum mismatch for {path}: registry {expected[:12]}..., file {actual[:12]}..."
            )
    if not (entry.tokenizer_dir / "tokenizer.json").is_file():
        raise RegistryError(f"missing tokenizer in {entry.tokenizer_dir}; run `make model`")
