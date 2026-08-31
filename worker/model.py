from pathlib import Path

import numpy as np
import onnxruntime as ort
from transformers import AutoTokenizer


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

BASE_DIR = Path(__file__).resolve().parent.parent
ONNX_PATH = BASE_DIR / "model" / "minilm.onnx"


class EmbeddingModel:
    def __init__(self):
        print("EmbeddingModel init started", flush=True)
        print(f"Loading tokenizer: {MODEL_NAME}", flush=True)

        self.tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)

        print(f"Loading ONNX model: {ONNX_PATH}", flush=True)

        self.session = ort.InferenceSession(
            str(ONNX_PATH),
            providers=["CPUExecutionProvider"]
        )

        print("ONNX model loaded successfully", flush=True)

    @staticmethod
    def _mean_pool(last_hidden_state, attention_mask):
        mask = np.expand_dims(attention_mask, axis=-1)

        summed = np.sum(
            last_hidden_state * mask,
            axis=1
        )

        counts = np.clip(
            np.sum(mask, axis=1),
            a_min=1e-9,
            a_max=None
        )

        return summed / counts

    @staticmethod
    def _normalize(embeddings):
        norms = np.linalg.norm(
            embeddings,
            axis=1,
            keepdims=True
        )

        return embeddings / np.clip(
            norms,
            a_min=1e-12,
            a_max=None
        )

    def encode(self, texts: list[str]) -> np.ndarray:
        encoded = self.tokenizer(
            texts,
            return_tensors="np",
            padding=True,
            truncation=True
        )

        outputs = self.session.run(
            None,
            {
                "input_ids": encoded["input_ids"].astype(np.int64),
                "attention_mask": encoded["attention_mask"].astype(np.int64)
            }
        )

        embeddings = self._mean_pool(
            outputs[0],
            encoded["attention_mask"]
        )

        return self._normalize(embeddings)