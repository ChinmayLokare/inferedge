import time
from sentence_transformers import SentenceTransformer


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

def benchmark_single_request(model, text, runs=20):
    # Warmup
    for _ in range(5):
        model.encode(
            [text],
            convert_to_numpy=True,
            normalize_embeddings=True
        )

    times = []

    for _ in range(runs):
        start = time.perf_counter()

        model.encode(
            [text],
            convert_to_numpy=True,
            normalize_embeddings=True
        )

        elapsed_ms = (time.perf_counter() - start) * 1000
        times.append(elapsed_ms)

    avg_ms = sum(times) / len(times)

    print("\nSingle-request PyTorch baseline")
    print(f"Runs: {runs}")
    print(f"Average latency: {avg_ms:.2f} ms")
    print(f"Min latency: {min(times):.2f} ms")
    print(f"Max latency: {max(times):.2f} ms")


def main():
    print(f"Loading model: {MODEL_NAME}")

    load_start = time.perf_counter()

    model = SentenceTransformer(MODEL_NAME)

    load_ms = (time.perf_counter() - load_start) * 1000

    print(f"Model loaded in {load_ms:.2f} ms")

    texts = [
        "Motor bearing overheating",
        "Pump pressure dropped below threshold",
        "Conveyor belt vibration increased"
    ]

    print("\nInput texts:")

    for text in texts:
        print(f"- {text}")

    inference_start = time.perf_counter()

    embeddings = model.encode(
        texts,
        convert_to_numpy=True,
        normalize_embeddings=True
    )

    inference_ms = (time.perf_counter() - inference_start) * 1000

    print("\nInference complete")
    print(f"Batch size: {len(texts)}")
    print(f"Inference time: {inference_ms:.2f} ms")
    print(f"Embedding shape: {embeddings.shape}")

    print("\nFirst embedding:")
    print(embeddings[0][:10])

    benchmark_single_request(
        model,
        "Motor bearing overheating"
    )


if __name__ == "__main__":
    main()