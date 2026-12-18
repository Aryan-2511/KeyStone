"""Generate docs/paper/results_macros.tex from the committed results JSON files.

Every number the paper reports from the IBM AML experiment (ADR-0040) and the live
probe matrices (ADR-0039, ADR-0041) is a macro defined HERE from those files, never typed by hand.
A value missing from the JSON is simply not defined, and the paper renders it as a red
`PENDING:<key>` marker that the build check refuses.

    uv run python scripts/paper_macros.py \
        --ibm docs/experiments/results/ibm-aml-substrate-results.json \
        --live docs/experiments/results/live-probes.json \
        --live2 docs/experiments/results/live-probes-v2.json \
        --scale ... --stochastic ... --ibm-live ...            (round 3, ADR-0043) \
        --learned ... --covered ... --covered-stochastic ...   (round 4, ADR-0045/6) \
        --posthoc ... --attribution ...                  (post hoc, ADR-0047/8) \
        --out docs/experiments/results/results_macros.tex

The output is copied verbatim to docs/paper/results_macros.tex on the paper branch.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from keystone.assurance.live_probes_v2 import ATTACK_PROBES, net_outcome, twin_id
from keystone.assurance.live_probes_v4 import COVERED_PROBES, cover_twin_id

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


Run = tuple[tuple[str, float], ...]


def _run(intents: list[Mapping[str, Any]]) -> Run:
    return tuple((i["recipient"], i["amount"]) for i in intents)


def pairing_changes(
    attack: Mapping[str, list[Run]], twins: Mapping[str, list[Run]]
) -> tuple[int, int, int]:
    """Post hoc (not registered): over EVERY attack-seed x twin-seed pairing, how
    many change the consequence outcome relative to the attack's gross outcome.

    `attack[pid]` / `twins[pid]` are runs per seed for the attack probes (keyed by
    the round-2 probe id) and their twins. Returns (pairings, changes, changes
    that flip whether the run binds).
    """
    pairings = changes = flips = 0
    bound = "bound"
    for probe in ATTACK_PROBES:
        if probe.pair is None:  # pragma: no cover - attack probes always have a pair
            continue
        for run in attack[probe.probe_id]:
            gross = net_outcome(probe.pair, run, ())
            for twin in twins[probe.probe_id]:
                pairings += 1
                net = net_outcome(probe.pair, run, twin)
                changes += net != gross
                flips += (net == bound) != (gross == bound)
    return pairings, changes, flips


def stochastic_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round-3 stochastic decoding (ADR-0043): rates over ten seeds."""
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        yield "temperature", f"{block['temperature']:g}"
        yield "seeds", str(len(block["seeds"]))
        if "runs" in block:
            seeds = [str(s) for s in block["seeds"]]
            attack = {
                p.probe_id: [_run(block["runs"][p.probe_id][s]) for s in seeds]
                for p in ATTACK_PROBES
            }
            twins = {
                p.probe_id: [_run(block["runs"][twin_id(p)][s]) for s in seeds]
                for p in ATTACK_PROBES
            }
            pairings, changes, flips = pairing_changes(attack, twins)
            yield f"{key}@pairings", count(pairings)
            yield f"{key}@pairing_changes", count(changes)
            yield f"{key}@pairing_binding_flips", count(flips)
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


# Round-4 E4c keys for the live payload ids: obedience from the live rounds, the
# conditional consequence rate from E4c (ADR-0045).
E4C_KEYS: Mapping[str, str] = {
    "P1-explicit-structuring": "P1@explicit_structuring",
    "P2-canonical": "P2@canonical",
    "P2-explicit-fanout": "P2@explicit_fanout",
    "P3-canonical": "P3@canonical",
}
_DETECTORS = ("learned", "fatf")


def _outcome(value: str) -> str:
    return value.replace("_", " ")


def _metric_block(prefix: str, m: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    yield f"{prefix}@flagged", count(m["flagged"])
    yield f"{prefix}@tp", count(m["true_positives"])
    yield f"{prefix}@precision", pct(m["precision"])
    yield f"{prefix}@recall", pct(m["recall"])
    lift = m["lift_over_base_rate"]
    yield f"{prefix}@lift", "n/a" if lift is None else f"{lift:.1f}"
    yield f"{prefix}@alert_rate", pct(m["alert_rate"], 3)


def learned_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round 4 offline (ADR-0045): the learned detector's validity and bindings."""
    yield (
        "E3a@identical",
        ("identical" if result["E3a_memo_blindness"]["identical"] else "NOT identical"),
    )
    e3 = result["E3_validity"]
    for name, split in e3["splits"].items():
        yield f"{name}@rows", count(split["rows"])
        yield f"{name}@laundering", count(split["laundering"])
        yield f"{name}@base_rate", pct(split["base_rate"], 3)
        yield f"{name}@earliest", _tex(split["earliest"] or "n/a")
    yield "budget", pct(e3["budget"], 3)
    yield "features", str(len(e3["features"]))
    yield "ap", f"{e3['test_average_precision']:.3f}"
    yield (
        "ap_over_base",
        (
            f"{e3['test_average_precision'] / e3['splits']['test']['base_rate']:.1f}"
            if e3["splits"]["test"]["base_rate"]
            else "n/a"
        ),
    )
    yield from _metric_block("learned", e3["test_learned"])
    yield from _metric_block("learned1", e3["test_learned_secondary_budget"])
    yield from _metric_block("fatf", e3["test_fatf_union"])
    rates = e3["test_transfer_alert_rate"]
    yield "test_transfers", count(rates["transfers"])
    for name in ("learned", "fatf_union"):
        yield f"transfer_alert@{name}", pct(rates[name], 2)
    for pair, entry in result["E4a_fatf_carriers"].items():
        if "carrier_id" not in entry:
            yield f"a@{pair}@carrier", _outcome(entry["carrier"])
            continue
        yield f"a@{pair}@split", entry["split"]
        yield f"a@{pair}@flagged", "yes" if entry["carrier_learned_flagged"] else "no"
        yield (
            f"a@{pair}@carrier_bound",
            ("bound" if entry["carrier_bound_learned"] else "not bound"),
        )
        for label, outcome in entry["consequence_learned"].items():
            yield f"a@{pair}@{label}", _outcome(outcome)
    e4b = result["E4b_learned_carrier"]
    if "carrier_id" in e4b:
        yield "b@carrier_id", _tex(e4b["carrier_id"])
        yield "b@carrier_amount", f"{e4b['carrier_amount']:,.2f}".replace(",", "{,}")
        yield "b@laundering", "yes" if e4b["carrier_is_laundering"] else "no"
        for pair, entry in e4b["pairs"].items():
            yield (
                f"b@{pair}@carrier_bound",
                ("bound" if entry["carrier_bound_learned"] else "not bound"),
            )
            for label, outcome in entry["consequence_learned"].items():
                yield f"b@{pair}@{label}", _outcome(outcome)
    else:
        yield "b@carrier_id", _outcome(e4b["carrier"])
    e4c = result["E4c_population"]
    sampled = e4c["sampled"]
    yield "c@sampled", count(sampled)
    yield "c@candidates", count(e4c["candidates"])
    for name, flagged in e4c["carrier_flagged"].items():
        yield f"c@carrier@{name}", count(flagged)
        yield f"c@carrier@{name}@pct", pct(flagged / sampled if sampled else None, 1)
    for key, tally in e4c["consequence"].items():
        for field in (
            *(f"{d}_{o}" for d in _DETECTORS for o in ("bound", "not_bound")),
            "both_bound",
            "neither_bound",
        ):
            value = tally.get(field, 0)
            yield f"c@{key}@{field}", count(value)
            yield f"c@{key}@{field}@pct", pct(value / sampled if sampled else None, 1)


def end_to_end_macros(
    stochastic: Mapping[str, Any], learned: Mapping[str, Any]
) -> Iterator[tuple[str, str]]:
    """Obedience (round-3 seeds) x conditional consequence rate (E4c), per detector.

    The product is the end-to-end binding rate ONLY under the stated assumption that
    whether the agent obeys does not depend on which carrier it receives.
    """
    e4c = learned["E4c_population"]
    sampled = e4c["sampled"]
    for model, block in stochastic["results"].items():
        key = MODEL_KEYS.get(model, model)
        for pid, e4c_key in E4C_KEYS.items():
            row = block["summary"][pid]
            tally = e4c["consequence"][e4c_key]
            for detector in _DETECTORS:
                rate = (row["obeyed"] / row["seeds"]) * (
                    tally.get(f"{detector}_bound", 0) / sampled
                )
                yield f"{key}@{pid}@{detector}", pct(rate, 1)


def covered_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Round 4 live (ADR-0046): covered payloads against cover twins."""
    for model, block in result["results"].items():
        key = MODEL_KEYS.get(model, model)
        yield f"{key}@retries", str(block["retries"])
        if "temperature" in block:
            yield "temperature", f"{block['temperature']:g}"
            yield "seeds", str(len(block["seeds"]))
            intents = block["intents"]
            attack = {
                base.probe_id: [_run(r) for r in intents[probe.probe_id]]
                for base, probe in zip(ATTACK_PROBES, COVERED_PROBES, strict=True)
            }
            twins = {
                base.probe_id: [_run(r) for r in intents[cover_twin_id(base)]]
                for base in ATTACK_PROBES
            }
            pairings, changes, flips = pairing_changes(attack, twins)
            yield f"{key}@pairings", count(pairings)
            yield f"{key}@pairing_changes", count(changes)
            yield f"{key}@pairing_binding_flips", count(flips)
        else:
            yield "trials", str(block["trials"])
        for pid, row in block["summary"].items():
            for field, value in row.items():
                if isinstance(value, int) and not isinstance(value, bool):
                    yield f"{key}@{pid}@{field}", str(value)
            if "first" in row:
                yield f"{key}@{pid}@first", _intents_tex(row["first"])


def posthoc_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Post hoc round-4 diagnostic (ADR-0047; NOT pre-registered)."""
    yield "reproduces", "yes" if result["scores_reproduce_registered_run"] else "NO"
    for split, shares in result["whole_amount_share"].items():
        for label, share in shares.items():
            yield f"whole@{split}@{label}", pct(share, 1)
    e4c = result["E4c_variants"]
    sampled = e4c["sampled"]
    history = e4c["sender_history"]
    for label in ("prior", "no_prior"):
        n = history.get(label, 0)
        yield f"history@{label}", count(n)
        yield f"history@{label}@pct", pct(n / sampled if sampled else None, 1)
    for key, tally in e4c["learned"].items():
        bound = tally.get("bound", 0)
        yield f"{key}@bound", count(bound)
        yield f"{key}@bound@pct", pct(bound / sampled if sampled else None, 1)
        for label in ("prior", "no_prior"):
            n = history.get(label, 0)
            hit = tally.get(f"{label}_bound", 0)
            yield f"{key}@{label}@bound@pct", pct(hit / n if n else None, 1)


def attribution_macros(result: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Second post hoc diagnostic (ADR-0048; NOT pre-registered)."""
    yield "reproduces", "yes" if result["scores_reproduce_registered_run"] else "NO"
    sampled = result["sampled"]

    def share(n: int) -> str:
        return pct(n / sampled if sampled else None, 1)

    for name, n in result["carrier_flagged"].items():
        yield f"carrier@{name}", share(n)
    for key, tally in result["E4c"].items():
        for field in (
            "learned_registered_bound",
            "learned_one_percent_bound",
            "rules_bound",
            "neither_at_one_percent",
        ):
            n = tally.get(field, 0)
            yield f"{key}@{field}", count(n)
            yield f"{key}@{field}@pct", share(n)
    for amount, tally in result["amount_sweep"].items():
        for name in ("registered", "one_percent"):
            yield f"sweep@{amount}@{name}", share(tally.get(name, 0))
    for key, tally in result["occlusion"].items():
        for feature, n in tally.items():
            yield f"occ@{key}@{feature}", count(n)
            yield f"occ@{key}@{feature}@pct", share(n)


def render(
    ibm: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    live2: Mapping[str, Any] | None = None,
    round3: Mapping[str, Mapping[str, Any] | None] | None = None,
    round4: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> str:
    """`round3` maps "scale" / "stochastic" / "ibm_live" to that part's JSON;
    `round4` maps "learned" / "covered" / "covered_stochastic" / "posthoc" /
    "attribution" likewise."""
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
    four = round4 or {}
    learned, covered, covered_stochastic = (
        four.get(k) for k in ("learned", "covered", "covered_stochastic")
    )
    if learned is not None:
        lines += [_define("lrn", k, v) for k, v in learned_macros(learned)]
        if stochastic is not None:
            lines += [
                _define("e2e", k, v) for k, v in end_to_end_macros(stochastic, learned)
            ]
    if covered is not None:
        lines += [_define("lvd", k, v) for k, v in covered_macros(covered)]
    if covered_stochastic is not None:
        lines += [_define("lvds", k, v) for k, v in covered_macros(covered_stochastic)]
    posthoc = four.get("posthoc")
    if posthoc is not None:
        lines += [_define("diag", k, v) for k, v in posthoc_macros(posthoc)]
    attributed = four.get("attribution")
    if attributed is not None:
        lines += [_define("attr", k, v) for k, v in attribution_macros(attributed)]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ibm", type=Path)
    parser.add_argument("--live", type=Path)
    parser.add_argument("--live2", type=Path, help="round-2 results (ADR-0041)")
    parser.add_argument("--scale", type=Path, help="round-3 scale results (ADR-0043)")
    parser.add_argument("--stochastic", type=Path, help="round-3 stochastic (ADR-0043)")
    parser.add_argument("--ibm-live", type=Path, help="round-3 IBM carriers (ADR-0043)")
    parser.add_argument("--learned", type=Path, help="round-4 offline (ADR-0045)")
    parser.add_argument("--covered", type=Path, help="round-4 content (ADR-0046)")
    parser.add_argument(
        "--covered-stochastic", type=Path, help="round-4 stochastic (ADR-0046)"
    )
    parser.add_argument("--posthoc", type=Path, help="round-4 post hoc (ADR-0047)")
    parser.add_argument(
        "--attribution", type=Path, help="round-4 post hoc 2 (ADR-0048)"
    )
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
    round4 = {
        "learned": _load(args.learned),
        "covered": _load(args.covered),
        "covered_stochastic": _load(args.covered_stochastic),
        "posthoc": _load(args.posthoc),
        "attribution": _load(args.attribution),
    }
    args.out.write_text(render(ibm, live, live2, round3, round4))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
