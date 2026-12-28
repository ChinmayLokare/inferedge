"""Shared test setup. The worker uses flat imports (`from model import ...`),
so its folder goes on sys.path. Tests never load the real ONNX model."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class FakeModel:
    """Stands in for EmbeddingModel. Records each batch it was given."""

    def __init__(self, dim: int = 3, fail: bool = False):
        self.dim = dim
        self.fail = fail
        self.batches: list[list[str]] = []

    def encode(self, texts: list[str]) -> np.ndarray:
        self.batches.append(list(texts))
        if self.fail:
            raise RuntimeError("fake model failure")
        # Row i is filled with len(text_i), so tests can match outputs to inputs.
        return np.array([[float(len(t))] * self.dim for t in texts], dtype=np.float32)


@pytest.fixture
def fake_model() -> FakeModel:
    return FakeModel()
