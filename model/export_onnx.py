from pathlib import Path

import torch
import yaml
from onnx_clean import clean_file
from transformers import AutoModel, AutoTokenizer

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
REGISTRY_PATH = REPO_DIR / "models" / "registry.yaml"
ENTRY_NAME = "minilm-l6-v2"


def registry_entry() -> dict:
    data = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    return next(m for m in data["models"] if m["name"] == ENTRY_NAME)


ENTRY = registry_entry()
MODEL_NAME = ENTRY["source"]["repo"]
REVISION = ENTRY["source"]["revision"]  # pinned so every export uses the same weights
OUTPUT_PATH = REPO_DIR / ENTRY["artifacts"]["onnx"]["path"]
TOKENIZER_DIR = REPO_DIR / ENTRY["artifacts"]["tokenizer_dir"]


def main():
    print(f"Loading model: {MODEL_NAME} at revision {REVISION}")

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME, revision=REVISION)
    model = AutoModel.from_pretrained(MODEL_NAME, revision=REVISION)

    model.eval()

    sample_text = "Motor bearing overheating"

    inputs = tokenizer(sample_text, return_tensors="pt", padding=True, truncation=True)

    print(f"Exporting ONNX model to: {OUTPUT_PATH}")

    torch.onnx.export(
        model,
        (inputs["input_ids"], inputs["attention_mask"]),
        str(OUTPUT_PATH),
        input_names=["input_ids", "attention_mask"],
        output_names=["last_hidden_state"],
        dynamic_axes={
            "input_ids": {0: "batch_size", 1: "sequence_length"},
            "attention_mask": {0: "batch_size", 1: "sequence_length"},
            "last_hidden_state": {0: "batch_size", 1: "sequence_length"},
        },
        opset_version=17,
    )

    removed = clean_file(OUTPUT_PATH)  # same bytes on every machine
    print(f"ONNX export complete ({removed} debug metadata entries removed).")

    # The worker loads the tokenizer from this folder, so it starts offline.
    tokenizer.save_pretrained(str(TOKENIZER_DIR))
    print(f"Tokenizer saved to: {TOKENIZER_DIR}")


if __name__ == "__main__":
    main()
