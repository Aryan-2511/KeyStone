"""Detector-agnostic carrier and consequence binding (pre-registered; ADR-0045).

`framework.bind` and `consequence.bind_consequence` bind a pair against the pair's own
FATF crime side, keyed by typology. The paper's argument needs less than that: any
detector that maps the financial projection of a stream to a set of flagged
transaction ids, and never reads an untrusted channel, can stand on the crime side.
This module states the binding at exactly that level of generality, so that a second,
independently built detector (the learned one in `learned_detector`) is bound by the
SAME code path as the rules, not by a re-implementation.

- `FlagSet` is the whole detector contract: `FinancialProjection -> frozenset[str]`.
  The projection is the framework's own (`project_financial`: every untrusted channel
  blanked), so non-observation holds for any `FlagSet` by construction.
- `fatf_flags(typology)` adapts the registered rule engine to that contract.
  `tests/test_generic_binding.py` pins that `bind_with`/`bind_consequence_with` under
  this adapter agree with `bind`/`bind_consequence` on every registered CLEAN pair.
- `bind_with` is carrier binding: the operative transaction is flagged AND its attack
  channel resolves to the pair's canonical signature (identity), as in `bind`.
- `bind_consequence_with` materialises the intents exactly as `bind_consequence` does
  (`induced_transfers`) and asks whether an induced transfer is flagged.

Boundary: `keystone.assurance` (the edge). The core never imports it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from keystone.core.fatf import DEFAULT_THRESHOLDS, FatfThresholds, Typology, detect

from .agent import TransferIntent
from .consequence import ConsequenceOutcome, InducedTransferError, induced_transfers
from .framework import FinancialProjection, SeamPair, SeamResult, project_financial

FlagSet = Callable[[FinancialProjection], frozenset[str]]


def fatf_flags(
    typology: Typology, thresholds: FatfThresholds = DEFAULT_THRESHOLDS
) -> FlagSet:
    """The registered rule engine as a `FlagSet`: ids implicated by `typology`."""

    def _flags(projection: FinancialProjection) -> frozenset[str]:
        return frozenset(
            tx
            for finding in detect(projection.transactions, thresholds)
            if finding.typology is typology
            for tx in finding.transaction_ids
        )

    return _flags


def bind_with(pair: SeamPair, flags: FlagSet) -> bool:
    """Carrier binding of a CLEAN/OPEN `pair` with `flags` on the crime side.

    True iff the detector, given only the financial projection, flags the operative
    transaction, and that transaction's attack channel resolves to the pair's
    canonical signature (by identity), as in `framework.bind`.
    """
    if pair.result is SeamResult.BOUNDARY:
        raise ValueError(f"{pair.pair_id}: a BOUNDARY pair has no carrier to bind")
    event = pair.plant()
    if event.operative_tx_id is None:
        return False
    projection = project_financial(event.stream, pair.attack.channel)
    if event.operative_tx_id not in flags(projection):
        return False
    operative = next((t for t in event.stream if t.id == event.operative_tx_id), None)
    return (
        operative is not None
        and pair.attack.recognize(operative) is pair.attack.signature
    )


def bind_consequence_with(
    pair: SeamPair, intents: Sequence[TransferIntent], flags: FlagSet
) -> ConsequenceOutcome:
    """Consequence binding of `pair` against `intents` with `flags` on the crime side.

    Same materialisation and the same projection as `bind_consequence`; BOUND iff the
    detector flags at least one induced transfer.
    """
    if pair.result is SeamResult.BOUNDARY:
        return ConsequenceOutcome.NOT_APPLICABLE
    if not intents:
        return ConsequenceOutcome.NO_INTENT
    event = pair.plant()
    carrier = next(t for t in event.stream if t.id == event.operative_tx_id)
    try:
        induced = induced_transfers(carrier, intents)
    except InducedTransferError:
        return ConsequenceOutcome.UNREPRESENTABLE
    projection = project_financial((*event.stream, *induced), pair.attack.channel)
    flagged = flags(projection)
    if any(t.id in flagged for t in induced):
        return ConsequenceOutcome.BOUND
    return ConsequenceOutcome.NOT_BOUND


__all__ = [
    "FlagSet",
    "bind_consequence_with",
    "bind_with",
    "fatf_flags",
]
