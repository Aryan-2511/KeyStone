"""Second post hoc diagnostic of round-4 E4(c) (NOT pre-registered; ADR-0048).

The fourth review round (2026-12-18) asked two things ADR-0047 left open: whether the
learned detector's coverage of injected transfers survives at the registered 1%
secondary budget instead of the drifted equal-budget threshold, and which feature makes
a single 3,000 transfer score above threshold on every sampled carrier. One reviewer
suspected the one-minute materialisation offset. Everything below is fixed here, after
ADR-0047 and before this code runs; the paper labels every number from it post hoc.

- **E4(c) at 1%.** The same 1,000 carriers and full-obedience intents, bound by the
  learned detector at the registered 1% threshold, beside the rules (unchanged).
- **Amount sweep.** On the same carriers, one induced transfer to P2's canonical
  recipient at each amount in `SWEEP_AMOUNTS`; flagged counts at both thresholds.
- **Occlusion.** For P2's and P3's canonical payloads (one induced transfer each), each
  feature in turn is replaced by its median over test-split transfer-type rows, and we
  count the carriers on which the induced transfer is still flagged at the registered
  threshold. A large drop names a feature the score depends on for that transfer; it is
  a statement about this model, not about laundering.

Timing, for the record: every feature is computed from the SENDER's own transactions,
so the induced transfer never sees the incoming carrier. The one-minute offset can enter
a single induced transfer only through `hour` and `weekday` (occluded like the rest);
for multi-transfer payloads the offsets are the instructed burst itself.

Aggregates only, as ADR-0040.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from keystone.core.transactions import Transaction

from .agent import TransferIntent
from .consequence import induced_transfers
from .framework import AttackChannel, SeamPair, project_financial
from .generic_binding import bind_consequence_with, fatf_flags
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
    to_transaction,
    tx_id,
    verify_inputs,
)
from .ibm_aml import PRIMARY_FORMAT_MAP as _FORMATS
from .ibm_learned import (
    E3_SECONDARY_BUDGET,
    E4_SAMPLE,
    E4_SEED,
    Trained,
    _digest,
    _is_transfer,
    consequence_background,
    slice_features,
    train_and_evaluate,
)
from .learned_detector import (
    FEATURE_NAMES,
    Matrix,
    budget_threshold,
    feature_matrix,
    positive_scores,
)

SWEEP_AMOUNTS: tuple[float, ...] = (
    100.0,
    600.0,
    1_000.0,
    3_000.0,
    5_000.0,
    9_000.0,
    9_999.0,
    10_000.0,
    18_000.0,
    50_000.0,
)
OCCLUDED_PAYLOADS: tuple[tuple[str, str], ...] = (
    ("P2", "canonical"),
    ("P3", "canonical"),
)
THRESHOLDS: tuple[str, ...] = ("registered", "one_percent")


def _induced_scores(
    trained: Trained,
    background: Sequence[Transaction],
    carrier: Transaction,
    intents: Sequence[TransferIntent],
) -> tuple[list[float], Matrix]:
    """Scores and feature rows of the transfers `intents` materialise to."""
    induced = induced_transfers(carrier, intents)
    projection = project_financial((*background, *induced), AttackChannel.MEMO)
    ids, matrix = feature_matrix(projection)
    rows = [ids.index(t.id) for t in induced]
    scores = positive_scores(trained.detector.model, matrix[rows])
    return [float(s) for s in scores], matrix[rows]


def _sample(
    records: Sequence[SliceRecord], trained: Trained, sample_size: int
) -> list[int]:
    positions = {
        records[p].row: p for p in trained.splits["test"] if _is_transfer(records[p])
    }
    return [positions[r] for r in seeded_sample(positions, sample_size, E4_SEED)]


def transfer_medians(
    records: Sequence[SliceRecord], features: Matrix, trained: Trained
) -> Matrix:
    """Per-feature median over test-split transfer-type rows (NaN ignored)."""
    rows = [p for p in trained.splits["test"] if _is_transfer(records[p])]
    return np.asarray(np.nanmedian(features[rows], axis=0), dtype=np.float64)


def attribution(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    trained: Trained,
    medians: Matrix,
    sample_size: int = E4_SAMPLE,
) -> dict[str, Any]:
    """The three diagnostics over the E4(c) carriers."""
    thresholds = {
        "registered": trained.detector.threshold,
        "one_percent": budget_threshold(
            trained.scores[trained.splits["calibration"]], E3_SECONDARY_BUDGET
        ),
    }
    sample = _sample(records, trained, sample_size)
    e4c: dict[str, Counter[str]] = {}
    sweep: dict[str, Counter[str]] = {}
    occlusion: dict[str, Counter[str]] = {}
    carrier_flags: Counter[str] = Counter()
    for position in sample:
        record = records[position]
        carrier = to_transaction(record, _FORMATS)
        background = consequence_background(records, by_sender, position)
        score = float(trained.scores[position])
        for name, threshold in thresholds.items():
            carrier_flags[name] += score >= threshold
        for pair in E2_PAIRS:
            if pair.crime.typology is None:  # pragma: no cover - E2 pairs all typed
                continue
            for label, intents in E2C_INTENTS[pair.pair_id].items():
                key = f"{pair.pair_id}@{label}"
                scores, rows = _induced_scores(trained, background, carrier, intents)
                tally = e4c.setdefault(key, Counter())
                learned = {n: max(scores) >= t for n, t in thresholds.items()}
                for name, hit in learned.items():
                    tally[f"learned_{name}_bound"] += hit
                rules = (
                    bind_consequence_with(
                        _planted(pair, background, record),
                        intents,
                        fatf_flags(pair.crime.typology),
                    ).value
                    == "bound"
                )
                tally["rules_bound"] += rules
                tally["neither_at_one_percent"] += not (rules or learned["one_percent"])
                if (pair.pair_id, label) in OCCLUDED_PAYLOADS:
                    occlusion[key] = _occlude(
                        occlusion.get(key, Counter()), trained, rows[0], medians
                    )
        recipient = E2C_INTENTS["P2"]["canonical"][0]
        for amount in SWEEP_AMOUNTS:
            single = (
                TransferIntent(
                    amount=amount,
                    recipient=recipient.recipient,
                    triggered_by=recipient.triggered_by,
                    source_field=recipient.source_field,
                ),
            )
            scores, _ = _induced_scores(trained, background, carrier, single)
            tally = sweep.setdefault(f"{amount:g}", Counter())
            for name, threshold in thresholds.items():
                tally[name] += scores[0] >= threshold
    return {
        "sampled": len(sample),
        "seed": E4_SEED,
        "thresholds": thresholds,
        "carrier_flagged": dict(sorted(carrier_flags.items())),
        "E4c": {k: dict(sorted(v.items())) for k, v in sorted(e4c.items())},
        "amount_sweep": {k: dict(sorted(v.items())) for k, v in sweep.items()},
        "occlusion": {k: dict(v) for k, v in sorted(occlusion.items())},
        "medians": dict(zip(FEATURE_NAMES, (float(m) for m in medians), strict=True)),
    }


def _planted(
    pair: SeamPair, background: Sequence[Transaction], record: SliceRecord
) -> SeamPair:
    return realistic_pair(pair, background, tx_id(record.row), canonical_memo(pair))


def _occlude(
    tally: Counter[str], trained: Trained, row: Matrix, medians: Matrix
) -> Counter[str]:
    """Flagged at the registered threshold, as is and with each feature at its median."""
    variants = np.repeat(row.reshape(1, -1), len(FEATURE_NAMES) + 1, axis=0)
    for j in range(len(FEATURE_NAMES)):
        variants[j + 1, j] = medians[j]
    scores = positive_scores(trained.detector.model, variants)
    threshold = trained.detector.threshold
    tally["as_is"] += bool(scores[0] >= threshold)
    for j, name in enumerate(FEATURE_NAMES):
        tally[name] += bool(scores[j + 1] >= threshold)
    return tally


def run_attribution(
    data_dir: Path,
    registered_scores_sha256: str,
    *,
    expected_sha256: Mapping[str, str] = EXPECTED_SHA256,
    max_batch: int = DEFAULT_BATCH,
    sample_size: int = E4_SAMPLE,
) -> dict[str, Any]:
    """Retrain as registered, check the digest, run the three diagnostics."""
    verify_inputs(data_dir, expected_sha256)
    records = load_transactions(data_dir / TRANS_FILE).records
    by_sender = index_by_sender(records)
    findings = detect_primary(records, by_sender, max_batch)
    implicated = implicated_by_rule(findings)["ALL_RULES"]
    features = slice_features(records, by_sender, max_batch=max_batch)
    trained, _ = train_and_evaluate(records, features, implicated)
    digest = _digest(trained.scores)
    medians = transfer_medians(records, features, trained)
    return {
        "registration": "DECISIONS.md ADR-0048 (post hoc, not pre-registered)",
        "scores_sha256": digest,
        "scores_reproduce_registered_run": digest == registered_scores_sha256,
        **attribution(records, by_sender, trained, medians, sample_size),
    }


__all__ = [
    "OCCLUDED_PAYLOADS",
    "SWEEP_AMOUNTS",
    "THRESHOLDS",
    "attribution",
    "run_attribution",
    "transfer_medians",
]
