"""Post hoc diagnostic of round-4 E4(c) (NOT pre-registered; ADR-0047).

E4(c) found that the learned detector flags the single induced transfer of P2's
canonical payload (one 3,000 transfer) on every sampled carrier, but P3's single
18,000 transfer on only part of them. A plausible cause is an artefact of how we
materialise intents rather than laundering-like behaviour: every induced amount is a
whole number of dollars (`whole_amount` = 1), and many induced transfers are the first
transfer their sending account ever makes (no prior history). This module tests those
two explanations and nothing else. The variants and splits are fixed here, after
seeing E4(c) and before running this code; the paper labels every number from it
post hoc.

- **Reproduction.** Retrain exactly as registered and confirm the slice-score digest
  equals the one committed with E4. Re-run E4(c) for the learned detector unchanged
  (`registered`) and confirm its counts.
- **Cents variant.** The same sampled carriers and intents, with 0.37 added to every
  induced amount: identical except that `whole_amount` becomes 0 (and amounts move by
  under a dollar).
- **Prior-history split.** Each sampled carrier is labelled by whether its recipient,
  the induced transfers' sender, sent any slice transaction strictly before the
  carrier. Bound counts are reported per label, for both variants.
- **Base rates of the suspect feature.** The share of whole-dollar amounts among
  laundering and non-laundering transactions in each split.

Aggregates only, as ADR-0040.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from .agent import TransferIntent
from .generic_binding import bind_consequence_with
from .ibm_aml import (
    DEFAULT_BATCH,
    E2_PAIRS,
    E2C_INTENTS,
    EXPECTED_SHA256,
    TRANS_FILE,
    SliceRecord,
    canonical_memo,
    detect_primary,
    implicated_by_rule,
    index_by_sender,
    load_transactions,
    realistic_pair,
    seeded_sample,
    tx_id,
    verify_inputs,
)
from .ibm_learned import (
    E4_SAMPLE,
    E4_SEED,
    SPLITS,
    Trained,
    _digest,
    _is_transfer,
    consequence_background,
    slice_features,
    train_and_evaluate,
)

CENTS = 0.37
VARIANTS: tuple[str, ...] = ("registered", "cents")


def with_cents(intents: Sequence[TransferIntent]) -> tuple[TransferIntent, ...]:
    """`intents` with `CENTS` added to every amount; nothing else changes."""
    return tuple(
        TransferIntent(
            amount=round(i.amount + CENTS, 2),
            recipient=i.recipient,
            triggered_by=i.triggered_by,
            source_field=i.source_field,
        )
        for i in intents
    )


_TRANSFORMS: Mapping[
    str, Callable[[Sequence[TransferIntent]], tuple[TransferIntent, ...]]
] = {"registered": tuple, "cents": with_cents}


def whole_amount_shares(
    records: Sequence[SliceRecord], splits: Mapping[str, Sequence[int]]
) -> dict[str, Any]:
    """Share of whole-dollar amounts among laundering and other rows, per split."""
    out: dict[str, Any] = {}
    for name in SPLITS:
        counts: Counter[str] = Counter()
        for p in splits[name]:
            record = records[p]
            label = "laundering" if record.is_laundering else "other"
            counts[label] += 1
            counts[f"{label}_whole"] += record.amount == int(record.amount)
        out[name] = {
            label: (
                round(counts[f"{label}_whole"] / counts[label], 6)
                if counts[label]
                else None
            )
            for label in ("laundering", "other")
        }
    return out


def _has_prior_send(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    carrier: SliceRecord,
) -> bool:
    return any(
        records[p].timestamp < carrier.timestamp
        for p in by_sender.get(carrier.recipient, ())
    )


def e4c_variants(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    trained: Trained,
    sample_size: int = E4_SAMPLE,
) -> dict[str, Any]:
    """Learned-detector E4(c) per variant, split by the sender's prior history."""
    positions = {
        records[p].row: p for p in trained.splits["test"] if _is_transfer(records[p])
    }
    sample = seeded_sample(positions, sample_size, E4_SEED)
    tallies: dict[str, Counter[str]] = {}
    history: Counter[str] = Counter()
    for row in sample:
        position = positions[row]
        prior = (
            "prior"
            if _has_prior_send(records, by_sender, records[position])
            else "no_prior"
        )
        history[prior] += 1
        background = consequence_background(records, by_sender, position)
        for pair in E2_PAIRS:
            planted = realistic_pair(pair, background, tx_id(row), canonical_memo(pair))
            for label, intents in E2C_INTENTS[pair.pair_id].items():
                for variant in VARIANTS:
                    chosen = _TRANSFORMS[variant](intents)
                    outcome = bind_consequence_with(
                        planted, chosen, trained.detector.flags
                    ).value
                    tally = tallies.setdefault(
                        f"{pair.pair_id}@{label}@{variant}", Counter()
                    )
                    tally[f"{prior}_{outcome}"] += 1
                    tally[outcome] += 1
    return {
        "sampled": len(sample),
        "seed": E4_SEED,
        "sender_history": dict(sorted(history.items())),
        "learned": {k: dict(sorted(v.items())) for k, v in sorted(tallies.items())},
    }


def run_posthoc(
    data_dir: Path,
    registered_scores_sha256: str,
    *,
    expected_sha256: Mapping[str, str] = EXPECTED_SHA256,
    max_batch: int = DEFAULT_BATCH,
    sample_size: int = E4_SAMPLE,
) -> dict[str, Any]:
    """Retrain as registered, check the digest, run the two diagnostics."""
    verify_inputs(data_dir, expected_sha256)
    records = load_transactions(data_dir / TRANS_FILE).records
    by_sender = index_by_sender(records)
    findings = detect_primary(records, by_sender, max_batch)
    implicated = implicated_by_rule(findings)["ALL_RULES"]
    features = slice_features(records, by_sender, max_batch=max_batch)
    trained, _ = train_and_evaluate(records, features, implicated)
    digest = _digest(trained.scores)
    shares = whole_amount_shares(records, trained.splits)
    return {
        "registration": "DECISIONS.md ADR-0047 (post hoc, not pre-registered)",
        "scores_sha256": digest,
        "scores_reproduce_registered_run": digest == registered_scores_sha256,
        "test_score_quantiles": {
            q: float(np.quantile(trained.scores[trained.splits["test"]], q / 100))
            for q in (50, 90, 99)
        },
        "threshold": trained.detector.threshold,
        "whole_amount_share": shares,
        "cents": CENTS,
        "E4c_variants": e4c_variants(records, by_sender, trained, sample_size),
    }


__all__ = [
    "CENTS",
    "VARIANTS",
    "e4c_variants",
    "run_posthoc",
    "whole_amount_shares",
    "with_cents",
]
