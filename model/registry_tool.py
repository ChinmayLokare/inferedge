"""Check or update the artifact checksums in models/registry.yaml.

    python model/registry_tool.py check    # exit 1 if a file is missing or differs
    python model/registry_tool.py update   # write the current checksums

Exit codes: 0 ok, 1 mismatch or missing file, 2 bad usage.
"""

import hashlib
import re
import sys
from pathlib import Path

import yaml

REPO_DIR = Path(__file__).resolve().parent.parent
REGISTRY_PATH = REPO_DIR / "models" / "registry.yaml"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("check", "update"):
        print(__doc__)
        return 2
    mode = argv[1]

    text = REGISTRY_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    ok = True

    for entry in data["models"]:
        # Every artifact with a sha256 is checked: ONNX graph and weights for
        # ONNX models, the GGUF file for the LLM (M2 step 7).
        for artifact in entry["artifacts"].values():
            if not (isinstance(artifact, dict) and "sha256" in artifact):
                continue
            path = REPO_DIR / artifact["path"]
            if not path.is_file():
                print(f"MISSING {path} (run `make model`)")
                ok = False
                continue
            actual = sha256_file(path)
            expected = artifact["sha256"]
            if actual == expected:
                print(f"ok       {artifact['path']}  {actual[:12]}...")
            elif mode == "update":
                # Replace only this checksum line, keeping comments and layout.
                text = re.sub(
                    rf"(path: {re.escape(artifact['path'])}\n\s+sha256: )\S+",
                    rf'\g<1>"{actual}"',
                    text,
                )
                print(f"updated  {artifact['path']}  {actual[:12]}...")
            else:
                print(
                    f"MISMATCH {artifact['path']}: "
                    f"registry {expected[:12]}..., file {actual[:12]}..."
                )
                print("  If this export is intended: bump `version`, then run `update`.")
                ok = False

    if mode == "update":
        REGISTRY_PATH.write_text(text, encoding="utf-8", newline="\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
