import sys
import tomllib
from pathlib import Path

import numpy as np
import yaml
from sentence_transformers import SentenceTransformer

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
_REGISTRY = yaml.safe_load((REPO_DIR / "models" / "registry.yaml").read_text(encoding="utf-8"))
_ENTRY = next(m for m in _REGISTRY["models"] if m["name"] == "minilm-l6-v2")
MODEL_NAME = _ENTRY["source"]["repo"]
REVISION = _ENTRY["source"]["revision"]
THRESHOLDS_PATH = BASE_DIR / "parity.toml"

# Run the worker's own code (tokenizer, ONNX session, pooling, normalization,
# float32 output), so parity covers exactly what is served (M1 Problem 7).
sys.path.insert(0, str(REPO_DIR / "worker"))
from model import EmbeddingModel  # noqa: E402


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

    print("Running the worker's EmbeddingModel...")

    onnx_embeddings = EmbeddingModel(verify=False).encode(texts).astype(np.float64)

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
