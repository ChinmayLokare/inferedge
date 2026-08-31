import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from transformers import AutoTokenizer


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

BASE_DIR = Path(__file__).resolve().parent
ONNX_PATH = BASE_DIR / "minilm.onnx"


def mean_pooling(last_hidden_state, attention_mask):
    mask = np.expand_dims(attention_mask, axis=-1)

    masked_embeddings = last_hidden_state * mask

    summed = np.sum(masked_embeddings, axis=1)

    counts = np.clip(
        np.sum(mask, axis=1),
        a_min=1e-9,
        a_max=None
    )

    return summed / counts


def normalize(embeddings):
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


def main():
    print("Loading tokenizer...")

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)

    print("Loading ONNX Runtime session...")

    session = ort.InferenceSession(
        str(ONNX_PATH),
        providers=["CPUExecutionProvider"]
    )

    texts = [
        "Motor bearing overheating",
        "Pump pressure dropped below threshold",
        "Conveyor belt vibration increased"
    ]

    encoded = tokenizer(
        texts,
        return_tensors="np",
        padding=True,
        truncation=True
    )

    # Warmup
    for _ in range(5):
        session.run(
            None,
            {
                "input_ids": encoded["input_ids"].astype(np.int64),
                "attention_mask": encoded["attention_mask"].astype(np.int64)
            }
        )

    start = time.perf_counter()

    outputs = session.run(
        None,
        {
            "input_ids": encoded["input_ids"].astype(np.int64),
            "attention_mask": encoded["attention_mask"].astype(np.int64)
        }
    )

    inference_ms = (time.perf_counter() - start) * 1000

    last_hidden_state = outputs[0]

    embeddings = mean_pooling(
        last_hidden_state,
        encoded["attention_mask"]
    )

    embeddings = normalize(embeddings)

    print("\nONNX inference complete")
    print(f"Batch size: {len(texts)}")
    print(f"Inference time: {inference_ms:.2f} ms")
    print(f"Embedding shape: {embeddings.shape}")

    print("\nFirst embedding:")
    print(embeddings[0][:10])


if __name__ == "__main__":
    main()