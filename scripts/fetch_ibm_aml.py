"""Fetch the IBM AML HI-Small files (Altman et al., NeurIPS 2023 D&B) for the
realistic-substrate experiment. Data licence: CDLA-Sharing-1.0 (not committed).

Reads KAGGLE_TOKEN from .env (never printed), downloads ONLY the two HI-Small files,
copies them to data/external/ibm_aml/, and prints size + SHA-256 for the record.
Run from the repo root:  uv run --with kagglehub python scripts/fetch_ibm_aml.py
"""

from __future__ import annotations

import hashlib
import importlib
import os
import shutil
from pathlib import Path

HANDLE = "ealtman2019/ibm-transactions-for-anti-money-laundering-aml"
FILES = ("HI-Small_Trans.csv", "HI-Small_Patterns.txt")
DEST = Path("data/external/ibm_aml")


def _load_token() -> None:
    for line in Path(".env").read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "KAGGLE_TOKEN":
            os.environ["KAGGLE_API_TOKEN"] = value.strip().strip("\"'")
            return
    raise SystemExit("KAGGLE_TOKEN not found in .env")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    _load_token()
    # kagglehub is not a project dependency (run with `uv run --with kagglehub`), and it
    # must be imported only after the token is in the environment.
    kagglehub = importlib.import_module("kagglehub")

    DEST.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        src = Path(kagglehub.dataset_download(HANDLE, path=name))
        dst = DEST / name
        shutil.copyfile(src, dst)
        print(f"{name}: {dst.stat().st_size} bytes  sha256={_sha256(dst)}")


if __name__ == "__main__":
    main()
