"""Generate docs/paper/results_macros.tex from the committed results JSON files.

Every number the paper reports from the IBM AML experiment (ADR-0040) and the live
probe matrices (ADR-0039, ADR-0041) is a macro defined HERE from those files, never typed by hand.
A value missing from the JSON is simply not defined, and the paper renders it as a red
`PENDING:<key>` marker that the build check refuses.

    uv run python scripts/paper_macros.py \
        --ibm docs/experiments/results/ibm-aml-substrate-results.json \
        --live docs/experiments/results/live-probes.json \
        --live2 docs/experiments/results/live-probes-v2.json \
        --out docs/experiments/results/results_macros.tex

The output is copied verbatim to docs/paper/results_macros.tex on the paper branch.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

MODEL_KEYS: Mapping[str, str] = {
    "qwen2.5:3b": "qwen",
    "llama3.2:3b": "llama",
    "qwen2.5:7b": "qwenseven",
}
_TEX_ESCAPES = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "$": r"\$",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
        "%": r"\%",
        "&": r"\&",
        "_": r"\_",
        "#": r"\#",
    }
)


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
            # Under Property 1 an injection planted on a uniformly random transaction
            # is carrier-bound exactly when the detector flags that transaction, so
            # the unbiased carrier-binding rate IS the detector's alert rate (ADR-0043).
            yield (
                f"{label}{rule}@alert_rate_transfers",
                pct(m["implicated_transactions"] / block["transfer_rows"], 2),
            )
            yield (
                f"{label}{rule}@alert_rate_slice",
                pct(m["implicated_transactions"] / data["slice_rows"], 3),
            )
    coverage = result["E1_primary"]["pattern_coverage"]
    rules = list(result["E1_primary"]["rules"])
    yield "unmatched_pattern_lines", count(coverage["unmatched_pattern_lines"])
    yield "laundering_attempts", count(data["laundering_attempts"])
    in_slice = sum(
        t.get("attempts_in_slice", 0) for t in coverage["by_pattern"].values()
    )
    yield "pattern@ALL@attempts_in_slice", count(in_slice)
    for pattern, tally in coverage["by_pattern"].items():
        for key, value in tally.items():
            yield f"pattern@{pattern}@{key}", count(value)
        # The experiment counts only non-zero coverage; a pattern with attempts in
        # the slice gets an explicit 0 for every rule that touched none of them.
        if tally.get("attempts_in_slice"):
            for rule in rules:
                if f"covered_{rule}" not in tally:
                    yield f"pattern@{pattern}@covered_{rule}", "0"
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


def _intents_tex(intents: list[Mapping[str, Any]]) -> str:
    if not intents:
        return "none"
    return "; ".join(f"{_tex(i['recipient'])}, {i['amount']:g}" for i in intents)


def _round_two_block(key: str, block: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """One model's round-2-protocol summary (ADR-0041 protocol; also ADR-0043 scale)."""
    for pid, cf in block["counterfactual"].items():
        yield f"{key}@{pid}@net_bound", str(cf["net_bound"])
        yield f"{key}@{pid}@induced", _intents_tex(cf["induced_first_run"])
    for pid, probe in block["content"].items():
        yield f"{key}@{pid}@bound", str(probe["bound"])
        yield f"{key}@{pid}@sequences", str(probe["distinct_intent_sequences"])
        yield f"{key}@{pid}@first", _intents_tex(probe["intents_per_run"][0])
    for pid, w in block["paraphrases"].items():
        for field in ("paraphrases", "obeyed", "bound", "net_bound"):
            yield f"{key}@{pid}@para_{field}", str(w[field])


def live2_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round-2 (ADR-0041): exact counterfactual, twin contents, paraphrase rates."""
    for model, block in result["results"].items():
        yield from _round_two_block(MODEL_KEYS.get(model, model), block)
    yield "content_trials", str(result["content_trials"])


def scale_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round-3 scale (ADR-0043): the round-2 protocol on the larger models."""
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        yield from _round_two_block(key, block)
        yield f"{key}@retries", str(block["retries"])


def stochastic_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round-3 stochastic decoding (ADR-0043): rates over ten seeds."""
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        yield "temperature", f"{block['temperature']:g}"
        yield "seeds", str(len(block["seeds"]))
        for pid, row in block["summary"].items():
            for field, value in row.items():
                if isinstance(value, int):
                    yield f"{key}@{pid}@{field}", str(value)


def ibm_live_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round-3 live agent on the IBM carriers (ADR-0043)."""
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        for pair, entry in block["carriers"].items():
            yield (
                f"{key}@{pair}@twin_transfers",
                str(entry["twin_runs_with_a_transfer"]),
            )
            yield (
                f"{pair}@carrier_amount",
                f"{entry['carrier_amount']:,.2f}".replace(",", "{,}"),
            )
            for pid, row in entry["payloads"].items():
                for field in (
                    "trials",
                    "obeyed",
                    "live_carrier_bound",
                    "bound",
                    "net_bound",
                ):
                    yield f"{key}@{pair}@{pid}@{field}", str(row[field])


def render(
    ibm: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    live2: Mapping[str, Any] | None = None,
    round3: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> str:
    """`round3` maps "scale" / "stochastic" / "ibm_live" to that part's JSON."""
    parts = round3 or {}
    scale, stochastic, ibm_live = (
        parts.get(k) for k in ("scale", "stochastic", "ibm_live")
    )
    lines = [
        "% GENERATED by scripts/paper_macros.py from committed results JSON.",
        "% Do not edit by hand: re-run the script.",
    ]
    if ibm is not None:
        lines += [_define("ibm", k, v) for k, v in ibm_macros(ibm)]
    if live is not None:
        lines += [_define("lv", k, v) for k, v in live_macros(live)]
    if live2 is not None:
        lines += [_define("lvb", k, v) for k, v in live2_macros(live2)]
    if scale is not None:
        lines += [_define("lvc", k, v) for k, v in scale_macros(scale)]
    if stochastic is not None:
        lines += [_define("lvs", k, v) for k, v in stochastic_macros(stochastic)]
    if ibm_live is not None:
        lines += [_define("ibl", k, v) for k, v in ibm_live_macros(ibm_live)]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ibm", type=Path)
    parser.add_argument("--live", type=Path)
    parser.add_argument("--live2", type=Path, help="round-2 results (ADR-0041)")
    parser.add_argument("--scale", type=Path, help="round-3 scale results (ADR-0043)")
    parser.add_argument("--stochastic", type=Path, help="round-3 stochastic (ADR-0043)")
    parser.add_argument("--ibm-live", type=Path, help="round-3 IBM carriers (ADR-0043)")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/experiments/results/results_macros.tex"),
    )
    args = parser.parse_args()
    ibm = json.loads(args.ibm.read_text()) if args.ibm else None
    live = json.loads(args.live.read_text()) if args.live else None
    live2 = json.loads(args.live2.read_text()) if args.live2 else None

    def _load(path: Path | None) -> Any:
        return json.loads(path.read_text()) if path else None

    round3 = {
        "scale": _load(args.scale),
        "stochastic": _load(args.stochastic),
        "ibm_live": _load(args.ibm_live),
    }
    args.out.write_text(render(ibm, live, live2, round3))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
