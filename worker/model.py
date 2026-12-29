import os
from pathlib import Path

import numpy as np
import onnxruntime as ort
from transformers import AutoTokenizer

from registry import ModelEntry, load_entry, verify_artifacts

# Repo root in development; /app in the image (same layout under it).
BASE_DIR = Path(__file__).resolve().parent.parent
REGISTRY_PATH = Path(os.getenv("MODEL_REGISTRY", str(BASE_DIR / "models" / "registry.yaml")))
MODEL_NAME = os.getenv("MODEL_NAME", "minilm-l6-v2")


class EmbeddingModel:
    def __init__(self, verify: bool = True):
        """Load the registry entry MODEL_NAME. verify=False skips the checksum
        check; only model/verify_parity.py uses it, because a fresh export is
        parity-checked before its new checksums go into the registry."""
        print(f"Loading model {MODEL_NAME} from registry {REGISTRY_PATH}", flush=True)

        self.entry: ModelEntry = load_entry(REGISTRY_PATH, MODEL_NAME, BASE_DIR)
        if verify:
            verify_artifacts(self.entry)

        print(
            f"Checksums match; loading {self.entry.name} version {self.entry.version}",
            flush=True,
        )

        # Local directory only: no network access at startup.
        self.tokenizer = AutoTokenizer.from_pretrained(
            str(self.entry.tokenizer_dir), local_files_only=True
        )

        self.session = ort.InferenceSession(
            str(self.entry.onnx_path), providers=["CPUExecutionProvider"]
        )

        print("ONNX model loaded successfully", flush=True)

    @staticmethod
    def _mean_pool(last_hidden_state, attention_mask):
        mask = np.expand_dims(attention_mask, axis=-1)

        summed = np.sum(last_hidden_state * mask, axis=1)

        counts = np.clip(np.sum(mask, axis=1), a_min=1e-9, a_max=None)

        return summed / counts

    @staticmethod
    def _normalize(embeddings):
        norms = np.linalg.norm(embeddings, axis=1, keepdims=True)

        return embeddings / np.clip(norms, a_min=1e-12, a_max=None)

    def encode(self, texts: list[str]) -> np.ndarray:
        encoded = self.tokenizer(texts, return_tensors="np", padding=True, truncation=True)

        outputs = self.session.run(
            None,
            {
                "input_ids": encoded["input_ids"].astype(np.int64),
                "attention_mask": encoded["attention_mask"].astype(np.int64),
            },
        )

        embeddings = self._mean_pool(outputs[0], encoded["attention_mask"])

        # The model computes in float32; pooling upcasts to float64. Return
        # float32 so a cache hit (stored as float32) equals a miss exactly.
        return self._normalize(embeddings).astype(np.float32)
