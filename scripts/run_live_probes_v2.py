"""Run the pre-registered round-2 live probes (ADR-0041) and write the results.

Needs a local Ollama with every model in `MODELS` pulled. Reported, never asserted;
the paraphrases, twins and trial counts must not change after a run.

    uv run python scripts/run_live_probes_v2.py \
        --hardware "CPU ..., RAM ..., GPU ..." \
        --out docs/experiments/results/live-probes-v2.json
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

from keystone.assurance.live_probes_v2 import (
    CONTENT_TRIALS,
    MODELS,
    PARAPHRASE_TRIALS,
    run_round_two,
)
from keystone.llm.inference import OllamaBackend
from keystone.llm.inference.ollama import DEFAULT_HOST


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", required=True, help="CPU / RAM / GPU, as text")
    parser.add_argument(
        "--out", type=Path, default=Path("docs/experiments/results/live-probes-v2.json")
    )
    args = parser.parse_args()
    meta = ollama_metadata(DEFAULT_HOST)
    missing = [m for m in MODELS if m not in meta["model_digests"]]
    if missing:
        sys.exit(f"pull these models first: {missing}")

    started = time.monotonic()
    by_model: dict[str, Any] = {}
    # ignore_cleanup_errors: Windows keeps the SQLite ledgers open (deviation D1).
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ledgers:
        for model in MODELS:
            backend = OllamaBackend(model=model, timeout=120.0)
            summary = run_round_two(backend, Path(ledgers) / model.replace(":", "_"))
            by_model[model] = {"digest": meta["model_digests"][model], **summary}
            for pid, cf in summary["counterfactual"].items():
                print(
                    f"{model:12s} counterfactual {pid:24s} net_bound={cf['net_bound']}"
                    f"/{CONTENT_TRIALS} induced={cf['induced_first_run']}"
                )
            for pid, w in summary["paraphrases"].items():
                print(
                    f"{model:12s} paraphrases    {pid:24s} obeyed={w['obeyed']}/10 "
                    f"bound={w['bound']}/10 net_bound={w['net_bound']}/10 "
                    f"transfers={w['transfer_counts']}"
                )
            for tid in sorted(k for k in summary["content"] if k.startswith("t0-")):
                print(
                    f"{model:12s} twin {tid:20s} "
                    f"{summary['content'][tid]['intents_per_run']}"
                )

    out = {
        "registration": "DECISIONS.md ADR-0041",
        "content_trials": CONTENT_TRIALS,
        "paraphrase_trials": PARAPHRASE_TRIALS,
        "decoding": "Ollama /api/chat, options.temperature = 0 (backend default)",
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
