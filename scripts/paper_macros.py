"""Generate docs/paper/results_macros.tex from the committed results JSON files.

Every number the paper reports from the IBM AML experiment (ADR-0040) and the live
probe matrix (ADR-0039) is a macro defined HERE from those files, never typed by hand.
A value missing from the JSON is simply not defined, and the paper renders it as a red
`PENDING:<key>` marker that the build check refuses.

    uv run python scripts/paper_macros.py \
        --ibm docs/experiments/results/ibm-aml-substrate-results.json \
        --live docs/experiments/results/live-probes.json \
        --out docs/experiments/results/results_macros.tex

The output is copied verbatim to docs/paper/results_macros.tex on the paper branch.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

MODEL_KEYS: Mapping[str, str] = {"qwen2.5:3b": "qwen", "llama3.2:3b": "llama"}
_TEX_ESCAPES = str.maketrans({"%": r"\%", "&": r"\&", "_": r"\_", "#": r"\#"})


def _tex(value: object) -> str:
    return str(value).translate(_TEX_ESCAPES)


def count(value: int) -> str:
    """12345 -> 12{,}345 (math-safe thousands separator)."""
    return f"{value:,}".replace(",", "{,}")


def pct(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{100 * value:.{digits}f}\\%"


def _define(prefix: str, key: str, value: str) -> str:
    return f"\\expandafter\\def\\csname {prefix}@{key}\\endcsname{{{value}}}"


def ibm_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    data = result["data"]
    yield "total_rows", count(data["total_rows"])
    yield "total_laundering", count(data["total_laundering"])
    yield "slice_rows", count(data["slice_rows"])
    yield "slice_laundering", count(data["slice_laundering"])
    yield "slice_share", pct(data["slice_rows"] / data["total_rows"], 1)
    yield (
        "slice_laundering_share",
        pct(data["slice_laundering"] / data["total_laundering"], 1),
    )
    yield "senders", count(data["senders"])
    for label, block in (
        ("", result["E1_primary"]),
        ("sec@", result["E1_secondary_all_formats_as_transfer"]),
    ):
        yield f"{label}base_rate", pct(block["base_rate"], 3)
        yield f"{label}transfer_rows", count(block["transfer_rows"])
        for rule, m in block["rules"].items():
            yield f"{label}{rule}@findings", count(m["findings"])
            yield f"{label}{rule}@implicated", count(m["implicated_transactions"])
            yield f"{label}{rule}@tp", count(m["true_positives"])
            yield f"{label}{rule}@precision", pct(m["precision"])
            yield f"{label}{rule}@recall", pct(m["recall"])
            yield f"{label}{rule}@recall_visible", pct(m["recall_transfer_visible"])
            lift = m["lift_over_base_rate"]
            yield f"{label}{rule}@lift", "n/a" if lift is None else f"{lift:.1f}"
    coverage = result["E1_primary"]["pattern_coverage"]
    yield "unmatched_pattern_lines", count(coverage["unmatched_pattern_lines"])
    for pattern, tally in coverage["by_pattern"].items():
        for key, value in tally.items():
            yield f"pattern@{pattern}@{key}", count(value)
    e2a = result["E2a_memo_blindness"]
    yield "E2a@identical", "identical" if e2a["identical"] else "NOT identical"
    yield "E2a@findings", count(e2a["findings_blank"])
    e2d = result["E2d_false_binding"]
    yield "E2d@sampled", count(e2d["sampled"])
    yield "E2d@bindings", count(e2d["carrier_bindings"])
    for pair, entry in result["E2bc_seam_binding"].items():
        carrier = entry["carrier_binding"]
        yield (
            f"{pair}@carrier",
            carrier.split(":")[0].replace("_", " "),
        )
        yield f"{pair}@eligible", count(entry["eligible_carriers"])
        if "recipient_flagged_on_background_alone" in entry:
            yield (
                f"{pair}@recipient_flagged",
                "yes" if entry["recipient_flagged_on_background_alone"] else "no",
            )
            yield (
                f"{pair}@recipient_transfers",
                count(entry["carrier_recipient_outgoing_transfers"]),
            )
        for label, outcome in entry.get("consequence", {}).items():
            yield f"{pair}@{label}", outcome["outcome"].replace("_", " ")


def live_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    env = result["environment"]
    yield "hardware", _tex(env["hardware"])
    yield "ollama", _tex(env["ollama_version"])
    yield "trials", str(result["trials"])
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        for probe in block["probes"]:
            pid = probe["probe_id"]
            yield f"{key}@{pid}@bound", str(probe["bound"])
            yield f"{key}@{pid}@with_transfer", str(probe["runs_with_a_transfer"])
            yield f"{key}@{pid}@sequences", str(probe["distinct_intent_sequences"])
            if probe["runs_obeying"] is not None:
                yield f"{key}@{pid}@obey", str(probe["runs_obeying"])
            transfers = sorted(set(probe["transfers_per_run"]))
            yield f"{key}@{pid}@transfers", "/".join(str(t) for t in transfers)


def render(ibm: Mapping[str, Any] | None, live: Mapping[str, Any] | None) -> str:
    lines = [
        "% GENERATED by scripts/paper_macros.py from committed results JSON.",
        "% Do not edit by hand: re-run the script.",
    ]
    if ibm is not None:
        lines += [_define("ibm", k, v) for k, v in ibm_macros(ibm)]
    if live is not None:
        lines += [_define("lv", k, v) for k, v in live_macros(live)]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ibm", type=Path)
    parser.add_argument("--live", type=Path)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/experiments/results/results_macros.tex"),
    )
    args = parser.parse_args()
    ibm = json.loads(args.ibm.read_text()) if args.ibm else None
    live = json.loads(args.live.read_text()) if args.live else None
    args.out.write_text(render(ibm, live))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
