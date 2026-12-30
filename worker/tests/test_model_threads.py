"""EmbeddingModel builds its ONNX session with the configured thread count
(M2 Problem 1). Everything heavy is faked: no real model or tokenizer."""

import model
from tests.conftest import FAKE_ENTRY


def test_session_uses_configured_threads(monkeypatch):
    captured = {}

    class FakeSession:
        def __init__(self, path, sess_options=None, providers=None):
            assert sess_options is not None
            captured["threads"] = sess_options.intra_op_num_threads
            captured["inter"] = sess_options.inter_op_num_threads
            captured["providers"] = providers

    monkeypatch.setattr(model, "load_entry", lambda *args: FAKE_ENTRY)
    monkeypatch.setattr(
        model.AutoTokenizer, "from_pretrained", staticmethod(lambda *a, **k: object())
    )
    monkeypatch.setattr(model.ort, "InferenceSession", FakeSession)
    monkeypatch.setattr(model, "INTRA_OP_THREADS", 1)

    model.EmbeddingModel(verify=False)

    assert captured == {"threads": 1, "inter": 1, "providers": ["CPUExecutionProvider"]}
