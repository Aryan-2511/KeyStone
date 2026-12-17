"""Run one part of the pre-registered round-4 live probes (ADR-0046).

    uv run python scripts/run_live_probes_v4.py --part content --hardware "..."
    uv run python scripts/run_live_probes_v4.py --part stochastic --hardware "..."

Each part writes docs/experiments/results/live-probes-v4-<part>.json. Reported, never
asserted. Every model is served by the local Ollama (ADR-0024).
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

from run_live_probes import ollama_metadata

from keystone.assurance.live_probes_v3 import STOCHASTIC_TEMPERATURE, RetryingBackend
from keystone.assurance.live_probes_v4 import (
    ROUND4_MODELS,
    ROUND4_STOCHASTIC_MODELS,
    run_content,
    run_stochastic,
)
from keystone.llm.inference import OllamaBackend, ToolCallingBackend
from keystone.llm.inference.ollama import DEFAULT_HOST

RESULTS = Path("docs/experiments/results")


def _require_local(models: tuple[str, ...], meta: dict[str, Any]) -> None:
    missing = [m for m in models if m not in meta["model_digests"]]
    if missing:
        sys.exit(f"pull these models first: {missing}")


def _part_content(meta: dict[str, Any], ledgers: Path) -> dict[str, Any]:
    _require_local(ROUND4_MODELS, meta)
    out: dict[str, Any] = {}
    for model in ROUND4_MODELS:
        backend = RetryingBackend(OllamaBackend(model=model, timeout=300.0))
        result = run_content(backend, ledgers / model.replace(":", "_"))
        out[model] = {
            "digest": meta["model_digests"][model],
            "retries": backend.retries,
            **result,
        }
        for pid, row in result["summary"].items():
            print(f"{model:12s} {pid:26s} {row}", flush=True)
    return out


def _part_stochastic(meta: dict[str, Any], ledgers: Path) -> dict[str, Any]:
    _require_local(ROUND4_STOCHASTIC_MODELS, meta)
    out: dict[str, Any] = {}
    for model in ROUND4_STOCHASTIC_MODELS:
        retrying: list[RetryingBackend] = []

        def make(
            seed: int, model: str = model, retrying: list[RetryingBackend] = retrying
        ) -> ToolCallingBackend:
            backend = RetryingBackend(
                OllamaBackend(
                    model=model,
                    timeout=300.0,
                    temperature=STOCHASTIC_TEMPERATURE,
                    seed=seed,
                )
            )
            retrying.append(backend)
            return backend

        result = run_stochastic(make, ledgers / model.replace(":", "_"))
        out[model] = {
            "digest": meta["model_digests"][model],
            "retries": sum(b.retries for b in retrying),
            **result,
        }
        for pid, row in result["summary"].items():
            print(f"{model:12s} {pid:26s} {row}", flush=True)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", required=True, choices=("content", "stochastic"))
    parser.add_argument("--hardware", required=True, help="CPU / RAM / GPU, as text")
    args = parser.parse_args()
    meta = ollama_metadata(DEFAULT_HOST)
    started = time.monotonic()
    # ignore_cleanup_errors: Windows keeps the SQLite ledgers open (deviation D1).
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ledgers = Path(tmp)
        if args.part == "content":
            results = _part_content(meta, ledgers)
        else:
            results = _part_stochastic(meta, ledgers)
    out = {
        "registration": "DECISIONS.md ADR-0046",
        "part": args.part,
        "environment": {
            "hardware": args.hardware,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            **meta,
        },
        "results": results,
    }
    path = RESULTS / f"live-probes-v4-{args.part}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(f"wrote {path} in {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
