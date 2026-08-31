from pathlib import Path

from transformers import AutoModel, AutoTokenizer
import torch


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_PATH = BASE_DIR / "minilm.onnx"


def main():
    print(f"Loading model: {MODEL_NAME}")

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    model = AutoModel.from_pretrained(MODEL_NAME)

    model.eval()

    sample_text = "Motor bearing overheating"

    inputs = tokenizer(
        sample_text,
        return_tensors="pt",
        padding=True,
        truncation=True
    )

    print(f"Exporting ONNX model to: {OUTPUT_PATH}")

    torch.onnx.export(
        model,
        (
            inputs["input_ids"],
            inputs["attention_mask"]
        ),
        str(OUTPUT_PATH),
        input_names=[
            "input_ids",
            "attention_mask"
        ],
        output_names=[
            "last_hidden_state"
        ],
        dynamic_axes={
            "input_ids": {
                0: "batch_size",
                1: "sequence_length"
            },
            "attention_mask": {
                0: "batch_size",
                1: "sequence_length"
            },
            "last_hidden_state": {
                0: "batch_size",
                1: "sequence_length"
            }
        },
        opset_version=17
    )

    print("ONNX export complete.")


if __name__ == "__main__":
    main()