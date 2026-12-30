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
# ONNX Runtime intra-op threads; 0 means ORT's default (one per visible core).
INTRA_OP_THREADS = int(os.getenv("ORT_INTRA_OP_THREADS", "1"))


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

        # Match ONNX Runtime's threads to the container's CPU limit. By default
        # it starts one thread per visible core (8 here), which burns a 1.5-CPU
        # quota in a fraction of each 100 ms period, and the container is then
        # throttled: 5 ms inferences took 70 to 90 ms at p90 (M2 Problem 1).
        options = ort.SessionOptions()
        options.intra_op_num_threads = INTRA_OP_THREADS
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(self.entry.onnx_path), sess_options=options, providers=["CPUExecutionProvider"]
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


RERANK_MODEL_NAME = os.getenv("RERANK_MODEL", "ms-marco-minilm-l6")


class RerankModel:
    """Cross-encoder reranker (M2 step 6): one relevance score per
    (query, passage) pair, higher is more relevant. Loaded from the registry
    like EmbeddingModel, with the same checksum check and thread setting."""

    def __init__(self, verify: bool = True):
        self.entry: ModelEntry = load_entry(REGISTRY_PATH, RERANK_MODEL_NAME, BASE_DIR)
        if verify:
            verify_artifacts(self.entry)
        self.tokenizer = AutoTokenizer.from_pretrained(
            str(self.entry.tokenizer_dir), local_files_only=True
        )
        options = ort.SessionOptions()
        options.intra_op_num_threads = INTRA_OP_THREADS
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(self.entry.onnx_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        print(f"Reranker {self.entry.name} version {self.entry.version} loaded", flush=True)

    def score(self, query: str, passages: list[str]) -> np.ndarray:
        encoded = self.tokenizer(
            [query] * len(passages),
            passages,
            return_tensors="np",
            padding=True,
            truncation=True,
            max_length=512,
        )
        (logits,) = self.session.run(
            None,
            {
                "input_ids": encoded["input_ids"].astype(np.int64),
                "attention_mask": encoded["attention_mask"].astype(np.int64),
                "token_type_ids": encoded["token_type_ids"].astype(np.int64),
            },
        )
        return np.asarray(logits).reshape(-1).astype(np.float32)
