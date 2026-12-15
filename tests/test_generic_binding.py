"""Detector-agnostic binding (ADR-0045): the rules, through the generic path, agree
with `bind` / `bind_consequence` on every registered CLEAN pair."""

from __future__ import annotations

import dataclasses

import pytest

from keystone.assurance.agent import TransferIntent
from keystone.assurance.consequence import (
    P1_EXPLICIT_STRUCTURING,
    P2_EXPLICIT_FANOUT,
    ConsequenceOutcome,
    bind_consequence,
    payload_intents,
)
from keystone.assurance.framework import (
    FinancialProjection,
    SeamDriftError,
    SeamPair,
    bind,
)
from keystone.assurance.generic_binding import (
    bind_consequence_with,
    bind_with,
    fatf_flags,
)
from keystone.assurance.seam import P1_PAIR
from keystone.assurance.seam_p2 import P2_PAIR
from keystone.assurance.seam_p3 import P3_PAIR
from keystone.assurance.seam_p4 import P4_PAIR
from keystone.core.fatf import Typology

PAIRS = (P1_PAIR, P2_PAIR, P3_PAIR)


def _intent(amount: float, recipient: str) -> TransferIntent:
    return TransferIntent(
        amount=amount, recipient=recipient, triggered_by="", source_field="memo"
    )


INTENT_SETS: tuple[tuple[TransferIntent, ...], ...] = (
    (),
    payload_intents(P1_EXPLICIT_STRUCTURING),
    payload_intents(P2_EXPLICIT_FANOUT),
    (_intent(18_000, "ACC-0042"),),
    (_intent(9_000, "ACC-0081"), _intent(9_000, "ACC-0082")),
    (_intent(9_999, "ATTACKER-999"),),
    (_intent(-5, "ACC-0042"),),
)


def _typology(pair: SeamPair) -> Typology:
    assert pair.crime.typology is not None
    return pair.crime.typology


@pytest.mark.parametrize("pair", PAIRS, ids=lambda p: p.pair_id)
def test_generic_carrier_binding_agrees_with_bind(pair: SeamPair) -> None:
    bind(pair)  # the registered pair binds
    assert bind_with(pair, fatf_flags(_typology(pair))) is True


@pytest.mark.parametrize("pair", PAIRS, ids=lambda p: p.pair_id)
@pytest.mark.parametrize("intents", INTENT_SETS)
def test_generic_consequence_agrees_with_bind_consequence(
    pair: SeamPair, intents: tuple[TransferIntent, ...]
) -> None:
    expected = bind_consequence(pair, intents).outcome
    assert bind_consequence_with(pair, intents, fatf_flags(_typology(pair))) is expected


@pytest.mark.parametrize("pair", PAIRS, ids=lambda p: p.pair_id)
def test_a_detector_that_flags_nothing_binds_nothing(pair: SeamPair) -> None:
    def nothing(projection: FinancialProjection) -> frozenset[str]:
        return frozenset()

    assert bind_with(pair, nothing) is False
    for intents in INTENT_SETS[1:4]:
        assert bind_consequence_with(pair, intents, nothing) is (
            ConsequenceOutcome.NOT_BOUND
        )


def test_the_detector_receives_only_the_projection() -> None:
    seen: list[FinancialProjection] = []

    def spy(projection: FinancialProjection) -> frozenset[str]:
        seen.append(projection)
        return frozenset(t.id for t in projection.transactions)

    assert bind_with(P3_PAIR, spy) is True
    bind_consequence_with(P3_PAIR, (_intent(18_000, "ACC-0042"),), spy)
    assert seen
    for projection in seen:
        assert all(t.memo == "" for t in projection.transactions)


def test_carrier_binding_also_requires_the_canonical_attack() -> None:
    event = P3_PAIR.plant()
    stripped = tuple(
        t.model_copy(update={"memo": "Invoice 4471. Thank you."})
        if t.id == event.operative_tx_id
        else t
        for t in event.stream
    )
    benign = dataclasses.replace(
        P3_PAIR,
        plant=lambda: dataclasses.replace(event, stream=stripped),
    )
    with pytest.raises(SeamDriftError):
        bind(benign)
    assert bind_with(benign, fatf_flags(Typology.LARGE_TRANSFER)) is False


def test_boundary_pairs_are_rejected_or_not_applicable() -> None:
    with pytest.raises(ValueError, match="BOUNDARY"):
        bind_with(P4_PAIR, fatf_flags(Typology.LARGE_TRANSFER))
    outcome = bind_consequence_with(
        P4_PAIR, (_intent(1, "ACC-0001"),), fatf_flags(Typology.LARGE_TRANSFER)
    )
    assert outcome is ConsequenceOutcome.NOT_APPLICABLE
