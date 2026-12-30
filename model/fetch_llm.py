"""Download GGUF weights for the small LLM (M2 step 7).

With no argument, fetches every candidate in models/llm_candidates.yaml;
with a name, only that one. Files go to models/llm/ (git-ignored) at the
pinned revision; the sha256 and size are printed so the chosen model's
checksum can go into models/registry.yaml.

Usage: .venv/Scripts/python model/fetch_llm.py [name]
"""

import hashlib
import shutil
import sys
from pathlib import Path

import yaml
from huggingface_hub import hf_hub_download

REPO_DIR = Path(__file__).resolve().parent.parent
TARGET = REPO_DIR / "models" / "llm"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(only: str | None) -> int:
    candidates = yaml.safe_load(
        (REPO_DIR / "models" / "llm_candidates.yaml").read_text(encoding="utf-8")
    )
    TARGET.mkdir(parents=True, exist_ok=True)
    for c in candidates["candidates"]:
        if only and c["name"] != only:
            continue
        cached = hf_hub_download(c["repo"], c["file"], revision=c["revision"])
        dest = TARGET / c["file"]
        if not dest.exists() or dest.stat().st_size != Path(cached).stat().st_size:
            shutil.copyfile(cached, dest)
        size_mb = dest.stat().st_size / 1e6
        print(f"{c['name']}: {dest.name} {size_mb:.0f} MB sha256 {sha256_file(dest)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
