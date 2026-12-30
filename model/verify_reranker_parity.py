"""Parity gate for the reranker (M2 step 6): PyTorch logits against the
worker's own RerankModel.score on the same pairs. Exit 1 on failure.

Thresholds: model/parity.toml [rerank]. The order of passages by score must
also be the same for every query."""

import sys
import tomllib
from pathlib import Path

import numpy as np
import torch
import yaml
from transformers import AutoModelForSequenceClassification, AutoTokenizer

REPO_DIR = Path(__file__).resolve().parent.parent
_ENTRY = next(
    m
    for m in yaml.safe_load((REPO_DIR / "models" / "registry.yaml").read_text(encoding="utf-8"))[
        "models"
    ]
    if m["name"] == "ms-marco-minilm-l6"
)
sys.path.insert(0, str(REPO_DIR / "worker"))
from model import RerankModel  # noqa: E402

CASES = {
    "Pump pressure dropped below threshold": [
        "Check the pump seals and the inlet valve when pressure drops.",
        "The cafeteria menu changes every Monday.",
        "Low discharge pressure often means a clogged pump filter.",
        "Conveyor belts need tension checks every month.",
    ],
    "Cooling fan failure detected": [
        "Replace the fan motor if it does not spin at startup.",
        "Pump pressure is measured in bar.",
        "Overheating follows when the cooling fan stops.",
    ],
}


def main() -> int:
    max_allowed = tomllib.loads((REPO_DIR / "model" / "parity.toml").read_text())["rerank"][
        "max_abs_diff"
    ]
    tokenizer = AutoTokenizer.from_pretrained(
        _ENTRY["source"]["repo"], revision=_ENTRY["source"]["revision"]
    )
    reference = AutoModelForSequenceClassification.from_pretrained(
        _ENTRY["source"]["repo"], revision=_ENTRY["source"]["revision"]
    ).eval()
    served = RerankModel(verify=False)

    worst = 0.0
    same_order = True
    for query, passages in CASES.items():
        with torch.no_grad():
            inputs = tokenizer(
                [query] * len(passages),
                passages,
                return_tensors="pt",
                padding=True,
                truncation=True,
            )
            expected = reference(**inputs).logits.reshape(-1).numpy()
        got = served.score(query, passages).astype(np.float64)
        worst = max(worst, float(np.max(np.abs(expected - got))))
        same_order &= list(np.argsort(-expected)) == list(np.argsort(-got))
        print(f"{query}\n  pytorch: {np.round(expected, 4)}\n  served:  {np.round(got, 4)}")

    passed = worst <= max_allowed and same_order
    print(
        f"\nMax absolute difference: {worst:.8f} (limit {max_allowed}); same ranking: {same_order}"
    )
    print("PARITY PASSED" if passed else "PARITY FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
