"""Run one part of the pre-registered round-3 live probes (ADR-0043).

    uv run python scripts/run_live_probes_v3.py --part scale --hardware "..."
    uv run python scripts/run_live_probes_v3.py --part stochastic --hardware "..."
    uv run python scripts/run_live_probes_v3.py --part ibm --hardware "..."

Each part writes its own JSON under docs/experiments/results/. Reported, never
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

from keystone.assurance.ibm_aml import (
    EXPECTED_SHA256,
    TRANS_FILE,
    detect_primary,
    index_by_sender,
    load_transactions,
    verify_inputs,
)
from keystone.assurance.ibm_live import IBM_LIVE_MODELS, run_ibm_live, select_carriers
from keystone.assurance.live_probes_v2 import run_round_two
from keystone.assurance.live_probes_v3 import (
    SCALE_MODELS,
    STOCHASTIC_MODELS,
    STOCHASTIC_TEMPERATURE,
    RetryingBackend,
    run_stochastic,
)
from keystone.llm.inference import OllamaBackend, ToolCallingBackend
from keystone.llm.inference.ollama import DEFAULT_HOST

RESULTS = Path("docs/experiments/results")


def _backend(model: str) -> RetryingBackend:
    return RetryingBackend(OllamaBackend(model=model, timeout=300.0))


def _require_local(models: list[str], meta: dict[str, Any]) -> None:
    missing = [m for m in models if m not in meta["model_digests"]]
    if missing:
        sys.exit(f"pull these models first: {missing}")


def _part_scale(meta: dict[str, Any], ledgers: Path) -> dict[str, Any]:
    _require_local(list(SCALE_MODELS), meta)
    out: dict[str, Any] = {}
    for model in SCALE_MODELS:
        backend = _backend(model)
        summary = run_round_two(
            backend, ledgers / model.replace(":", "_").replace("/", "_")
        )
        out[model] = {
            "digest": meta["model_digests"][model],
            "retries": backend.retries,
            **summary,
        }
        for pid, w in summary["paraphrases"].items():
            print(
                f"{model:30s} {pid:24s} obeyed={w['obeyed']}/10 "
                f"net_bound={w['net_bound']}/10"
            )
    return out


def _part_stochastic(meta: dict[str, Any], ledgers: Path) -> dict[str, Any]:
    _require_local(list(STOCHASTIC_MODELS), meta)
    out: dict[str, Any] = {}
    for model in STOCHASTIC_MODELS:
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
            print(f"{model:12s} {pid:24s} {row}")
    return out


def _part_ibm(meta: dict[str, Any], ledgers: Path, data_dir: Path) -> dict[str, Any]:
    _require_local(list(IBM_LIVE_MODELS), meta)
    verify_inputs(data_dir, EXPECTED_SHA256)
    data = load_transactions(data_dir / TRANS_FILE)
    by_sender = index_by_sender(data.records)
    carriers = select_carriers(
        data.records, by_sender, detect_primary(data.records, by_sender)
    )
    out: dict[str, Any] = {}
    for model in IBM_LIVE_MODELS:
        backend = _backend(model)
        result = run_ibm_live(backend, carriers, ledgers / model.replace(":", "_"))
        out[model] = {
            "digest": meta["model_digests"][model],
            "retries": backend.retries,
            "carriers": result,
        }
        for pair, entry in result.items():
            for pid, row in entry["payloads"].items():
                print(
                    f"{model:12s} {pair} {pid:24s} obeyed={row['obeyed']}/3 "
                    f"bound={row['bound']}/3 net_bound={row['net_bound']}/3"
                )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", required=True, choices=("scale", "stochastic", "ibm"))
    parser.add_argument("--hardware", required=True, help="CPU / RAM / GPU, as text")
    parser.add_argument("--data-dir", type=Path, default=Path("data/external/ibm_aml"))
    args = parser.parse_args()
    meta = ollama_metadata(DEFAULT_HOST)
    started = time.monotonic()
    # ignore_cleanup_errors: Windows keeps the SQLite ledgers open (deviation D1).
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ledgers = Path(tmp)
        if args.part == "scale":
            results = _part_scale(meta, ledgers)
        elif args.part == "stochastic":
            results = _part_stochastic(meta, ledgers)
        else:
            results = _part_ibm(meta, ledgers, args.data_dir)
    out = {
        "registration": "DECISIONS.md ADR-0043",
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
    path = RESULTS / f"live-probes-v3-{args.part}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(f"wrote {path} in {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
