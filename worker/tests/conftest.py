"""Shared test setup. The worker uses flat imports (`from model import ...`),
so its folder goes on sys.path. Tests never load the real ONNX model."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from registry import ModelEntry  # noqa: E402  (needs the sys.path line above)

FAKE_ENTRY = ModelEntry(
    name="fake-model",
    version="2000-01-01",
    task="embed",
    dim=3,
    normalization="lowercase_collapse_whitespace",
    onnx_path=Path("fake.onnx"),
    onnx_sha256="0" * 64,
    onnx_data_path=Path("fake.onnx.data"),
    onnx_data_sha256="0" * 64,
    tokenizer_dir=Path("fake-tokenizer"),
)


class FakeModel:
    """Stands in for EmbeddingModel. Records each batch it was given."""

    def __init__(self, dim: int = 3, fail: bool = False):
        self.dim = dim
        self.fail = fail
        self.batches: list[list[str]] = []
        self.entry = FAKE_ENTRY

    def encode(self, texts: list[str]) -> np.ndarray:
        self.batches.append(list(texts))
        if self.fail:
            raise RuntimeError("fake model failure")
        # Row i is filled with len(text_i), so tests can match outputs to inputs.
        return np.array([[float(len(t))] * self.dim for t in texts], dtype=np.float32)


@pytest.fixture
def fake_model() -> FakeModel:
    return FakeModel()


FAKE_RERANK_ENTRY = ModelEntry(
    name="fake-reranker",
    version="2000-01-02",
    task="rerank",
    dim=1,
    normalization="collapse_whitespace",
    onnx_path=Path("fake-rerank.onnx"),
    onnx_sha256="0" * 64,
    onnx_data_path=Path("fake-rerank.onnx.data"),
    onnx_data_sha256="0" * 64,
    tokenizer_dir=Path("fake-rerank-tokenizer"),
)


class FakeReranker:
    """Stands in for RerankModel: score = number of words the passage shares
    with the query, so tests can predict the order."""

    def __init__(self, verify: bool = True):
        self.entry = FAKE_RERANK_ENTRY
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query: str, passages: list[str]) -> np.ndarray:
        self.calls.append((query, list(passages)))
        words = set(query.lower().split())
        return np.array(
            [float(len(words & set(p.lower().split()))) for p in passages], dtype=np.float32
        )
