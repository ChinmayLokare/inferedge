"""Export the cross-encoder reranker to ONNX (M2 step 6).

Reads the `ms-marco-minilm-l6` entry of models/registry.yaml for the pinned
repo and revision and the output paths, exports the model's relevance logit
(one score per query-passage pair), and saves the tokenizer next to it so
the worker starts offline. Run through `make model`, which then checks
parity (model/verify_reranker_parity.py) and the registry checksums.
"""

from pathlib import Path

import torch
import yaml
from onnx_clean import clean_file
from transformers import AutoModelForSequenceClassification, AutoTokenizer

REPO_DIR = Path(__file__).resolve().parent.parent
REGISTRY_PATH = REPO_DIR / "models" / "registry.yaml"
ENTRY_NAME = "ms-marco-minilm-l6"

ENTRY = next(
    m
    for m in yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))["models"]
    if m["name"] == ENTRY_NAME
)
MODEL_NAME = ENTRY["source"]["repo"]
REVISION = ENTRY["source"]["revision"]
OUTPUT_PATH = REPO_DIR / ENTRY["artifacts"]["onnx"]["path"]
TOKENIZER_DIR = REPO_DIR / ENTRY["artifacts"]["tokenizer_dir"]


def main() -> None:
    print(f"Loading reranker: {MODEL_NAME} at revision {REVISION}")
    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME, revision=REVISION)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME, revision=REVISION)
    model.eval()

    inputs = tokenizer(
        ["Pump pressure dropped below threshold"],
        ["Check the pump seals when pressure drops."],
        return_tensors="pt",
        padding=True,
        truncation=True,
    )

    print(f"Exporting ONNX model to: {OUTPUT_PATH}")
    torch.onnx.export(
        model,
        (inputs["input_ids"], inputs["attention_mask"], inputs["token_type_ids"]),
        str(OUTPUT_PATH),
        input_names=["input_ids", "attention_mask", "token_type_ids"],
        output_names=["logits"],
        dynamic_axes={
            "input_ids": {0: "batch_size", 1: "sequence_length"},
            "attention_mask": {0: "batch_size", 1: "sequence_length"},
            "token_type_ids": {0: "batch_size", 1: "sequence_length"},
            "logits": {0: "batch_size"},
        },
        opset_version=17,
    )
    removed = clean_file(OUTPUT_PATH)  # same bytes on every machine
    print(f"ONNX export complete ({removed} debug metadata entries removed).")

    tokenizer.save_pretrained(str(TOKENIZER_DIR))
    print(f"Tokenizer saved to: {TOKENIZER_DIR}")


if __name__ == "__main__":
    main()
