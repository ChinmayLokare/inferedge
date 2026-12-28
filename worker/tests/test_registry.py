"""Registry tests with made-up artifacts in a temp folder (no real model)."""

import hashlib
from pathlib import Path

import pytest

from registry import RegistryError, load_entry, sha256_file, verify_artifacts

ONNX_BYTES = b"fake onnx graph"
DATA_BYTES = b"fake weights" * 100


def write_registry(
    root: Path,
    onnx_sha: str,
    data_sha: str,
    name: str = "tiny",
    normalization: str = "lowercase_collapse_whitespace",
) -> Path:
    path = root / "models" / "registry.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""models:
  - name: {name}
    version: "2000-01-01"
    task: embed
    runtime: onnxruntime
    dim: 8
    normalization: {normalization}
    artifacts:
      onnx: {{path: m/x.onnx, sha256: {onnx_sha}}}
      onnx_data: {{path: m/x.onnx.data, sha256: {data_sha}}}
      tokenizer_dir: m/tok
""",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def artifacts(tmp_path: Path) -> Path:
    (tmp_path / "m" / "tok").mkdir(parents=True)
    (tmp_path / "m" / "x.onnx").write_bytes(ONNX_BYTES)
    (tmp_path / "m" / "x.onnx.data").write_bytes(DATA_BYTES)
    (tmp_path / "m" / "tok" / "tokenizer.json").write_text("{}", encoding="utf-8")
    return tmp_path


def good_registry(root: Path) -> Path:
    return write_registry(
        root, hashlib.sha256(ONNX_BYTES).hexdigest(), hashlib.sha256(DATA_BYTES).hexdigest()
    )


def test_sha256_file_matches_hashlib(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"x" * 3_000_000)  # spans several read chunks

    assert sha256_file(path) == hashlib.sha256(b"x" * 3_000_000).hexdigest()


def test_load_entry_resolves_paths_against_root(artifacts):
    entry = load_entry(good_registry(artifacts), "tiny", artifacts)

    assert entry.version == "2000-01-01"
    assert entry.dim == 8
    assert entry.normalization == "lowercase_collapse_whitespace"
    assert entry.onnx_path == artifacts / "m" / "x.onnx"
    assert entry.tokenizer_dir == artifacts / "m" / "tok"


def test_matching_artifacts_pass(artifacts):
    verify_artifacts(load_entry(good_registry(artifacts), "tiny", artifacts))


def test_unknown_model_name_is_an_error(artifacts):
    with pytest.raises(RegistryError, match="not in"):
        load_entry(good_registry(artifacts), "other", artifacts)


def test_missing_registry_is_an_error(tmp_path):
    with pytest.raises(RegistryError, match="not found"):
        load_entry(tmp_path / "nope.yaml", "tiny", tmp_path)


def test_malformed_entry_is_an_error(tmp_path):
    path = tmp_path / "r.yaml"
    path.write_text("models:\n  - name: tiny\n    version: '1'\n", encoding="utf-8")

    with pytest.raises(RegistryError, match="malformed"):
        load_entry(path, "tiny", tmp_path)


@pytest.mark.parametrize("broken", ["onnx", "data"])
def test_checksum_mismatch_fails_closed(artifacts, broken):
    good_onnx = hashlib.sha256(ONNX_BYTES).hexdigest()
    good_data = hashlib.sha256(DATA_BYTES).hexdigest()
    registry = write_registry(
        artifacts,
        "f" * 64 if broken == "onnx" else good_onnx,
        "f" * 64 if broken == "data" else good_data,
    )

    with pytest.raises(RegistryError, match="checksum mismatch"):
        verify_artifacts(load_entry(registry, "tiny", artifacts))


def test_missing_artifact_fails_closed(artifacts):
    (artifacts / "m" / "x.onnx.data").unlink()

    with pytest.raises(RegistryError, match="missing artifact"):
        verify_artifacts(load_entry(good_registry(artifacts), "tiny", artifacts))


def test_missing_tokenizer_fails_closed(artifacts):
    (artifacts / "m" / "tok" / "tokenizer.json").unlink()

    with pytest.raises(RegistryError, match="missing tokenizer"):
        verify_artifacts(load_entry(good_registry(artifacts), "tiny", artifacts))


def test_real_registry_entry_loads():
    """The committed registry parses and names the served model."""
    root = Path(__file__).resolve().parents[2]
    entry = load_entry(root / "models" / "registry.yaml", "minilm-l6-v2", root)

    assert entry.dim == 384
    assert len(entry.onnx_sha256) == 64 and len(entry.onnx_data_sha256) == 64


@pytest.mark.parametrize("bad", ["0" * 64, "123", "z" * 64, "PLACEHOLDER"])
def test_checksum_must_be_quoted_hex(artifacts, bad):
    """An unquoted all-digit checksum is parsed by YAML as an int; reject it."""
    registry = write_registry(artifacts, bad, hashlib.sha256(DATA_BYTES).hexdigest())

    with pytest.raises(RegistryError, match="64-character hex"):
        load_entry(registry, "tiny", artifacts)


@pytest.mark.parametrize("rule", ["stem_words", "", "null"])
def test_unknown_normalization_is_an_error(artifacts, rule):
    path = write_registry(
        artifacts,
        hashlib.sha256(ONNX_BYTES).hexdigest(),
        hashlib.sha256(DATA_BYTES).hexdigest(),
        normalization=rule,
    )
    with pytest.raises(RegistryError, match="normalization"):
        load_entry(path, "tiny", artifacts)
