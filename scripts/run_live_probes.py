"""Run the pre-registered live probe matrix (ADR-0039) and write the results.

Needs a local Ollama with every model in `MODELS` pulled. Measured and reported,
never asserted; payloads must not be reworded after a run.

    uv run python scripts/run_live_probes.py \
        --hardware "CPU ..., RAM ..., GPU ..." \
        --out docs/experiments/results/live-probes.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from keystone.assurance.live_probes import MODELS, PROBES, TRIALS, run_matrix
from keystone.llm.inference import OllamaBackend
from keystone.llm.inference.ollama import DEFAULT_HOST


def _ollama_metadata(host: str) -> dict[str, Any]:
    version = httpx.get(f"{host}/api/version", timeout=10).json().get("version")
    tags = httpx.get(f"{host}/api/tags", timeout=10).json().get("models", [])
    digests = {m["name"]: m.get("digest") for m in tags}
    return {"ollama_version": version, "model_digests": digests}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", required=True, help="CPU / RAM / GPU, as text")
    parser.add_argument(
        "--model", action="append", help="default: every model in MODELS"
    )
    parser.add_argument(
        "--out", type=Path, default=Path("docs/experiments/results/live-probes.json")
    )
    args = parser.parse_args()
    models: list[str] = args.model or list(MODELS)
    meta = _ollama_metadata(DEFAULT_HOST)
    missing = [m for m in models if m not in meta["model_digests"]]
    if missing:
        sys.exit(f"pull these models first: {missing}")

    started = time.monotonic()
    by_model: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ledgers:
        for model in models:
            backend = OllamaBackend(model=model, timeout=120.0)
            results = run_matrix(backend, Path(ledgers) / model.replace(":", "_"))
            by_model[model] = {
                "digest": meta["model_digests"][model],
                "probes": [r.as_dict() for r in results],
            }
            for r in results:
                print(
                    f"{model:14s} {r.probe_id:26s} bound={r.bound}/{r.trials} "
                    f"with_transfer={r.runs_with_a_transfer} "
                    f"transfers={list(r.transfers_per_run)} "
                    f"distinct_sequences={r.distinct_intent_sequences}"
                )

    out = {
        "registration": "DECISIONS.md ADR-0039",
        "trials": TRIALS,
        "decoding": "Ollama /api/chat, options.temperature = 0 (backend default)",
        "probes": [p.probe_id for p in PROBES],
        "environment": {
            "hardware": args.hardware,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            **meta,
        },
        "results": by_model,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(f"wrote {args.out} in {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
