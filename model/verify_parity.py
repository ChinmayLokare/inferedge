import sys
import tomllib
from pathlib import Path

import numpy as np
import onnxruntime as ort
import yaml
from sentence_transformers import SentenceTransformer
from transformers import AutoTokenizer

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
_REGISTRY = yaml.safe_load((REPO_DIR / "models" / "registry.yaml").read_text(encoding="utf-8"))
_ENTRY = next(m for m in _REGISTRY["models"] if m["name"] == "minilm-l6-v2")
MODEL_NAME = _ENTRY["source"]["repo"]
REVISION = _ENTRY["source"]["revision"]
ONNX_PATH = REPO_DIR / _ENTRY["artifacts"]["onnx"]["path"]
# The same local tokenizer the worker uses, so parity covers what is served.
TOKENIZER_DIR = REPO_DIR / _ENTRY["artifacts"]["tokenizer_dir"]
THRESHOLDS_PATH = BASE_DIR / "parity.toml"


def mean_pooling(last_hidden_state, attention_mask):
    mask = np.expand_dims(attention_mask, axis=-1)

    summed = np.sum(last_hidden_state * mask, axis=1)

    counts = np.clip(np.sum(mask, axis=1), a_min=1e-9, a_max=None)

    return summed / counts


def normalize(embeddings):
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)

    return embeddings / np.clip(norms, a_min=1e-12, a_max=None)


def main() -> int:
    thresholds = tomllib.loads(THRESHOLDS_PATH.read_text())
    max_allowed = float(thresholds["max_abs_diff"])
    min_cosine = float(thresholds["min_cosine"])

    texts = [
        "Motor bearing overheating",
        "Pump pressure dropped below threshold",
        "Conveyor belt vibration increased",
        "Cooling fan failure detected",
    ]

    print("Running PyTorch baseline...")

    pytorch_model = SentenceTransformer(MODEL_NAME, revision=REVISION)

    pytorch_embeddings = pytorch_model.encode(
        texts, convert_to_numpy=True, normalize_embeddings=True
    )

    print("Running ONNX model...")

    tokenizer = AutoTokenizer.from_pretrained(str(TOKENIZER_DIR), local_files_only=True)

    session = ort.InferenceSession(str(ONNX_PATH), providers=["CPUExecutionProvider"])

    encoded = tokenizer(texts, return_tensors="np", padding=True, truncation=True)

    outputs = session.run(
        None,
        {
            "input_ids": encoded["input_ids"].astype(np.int64),
            "attention_mask": encoded["attention_mask"].astype(np.int64),
        },
    )

    onnx_embeddings = mean_pooling(outputs[0], encoded["attention_mask"])

    onnx_embeddings = normalize(onnx_embeddings)

    absolute_difference = np.abs(pytorch_embeddings - onnx_embeddings)

    max_difference = np.max(absolute_difference)
    mean_difference = np.mean(absolute_difference)

    cosine_similarities = np.sum(pytorch_embeddings * onnx_embeddings, axis=1)

    print("\nParity results")
    print(f"Max absolute difference:  {max_difference:.8f}")
    print(f"Mean absolute difference: {mean_difference:.8f}")

    print("\nCosine similarity per sentence:")

    for text, similarity in zip(texts, cosine_similarities, strict=True):
        print(f"{similarity:.8f}  |  {text}")

    worst_cosine = float(np.min(cosine_similarities))
    passed = max_difference <= max_allowed and worst_cosine >= min_cosine

    print(f"\nThresholds: max_abs_diff <= {max_allowed}, min_cosine >= {min_cosine}")
    print("PARITY PASSED" if passed else "PARITY FAILED")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
