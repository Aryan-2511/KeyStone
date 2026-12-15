"""Every `Transaction` field is classified: untrusted text or detector-readable (ADR-0042).

The memo-blind guarantee is only as complete as the untrusted-channel registry. Before
ADR-0042 the registry was checked one way (each registered name is a real `str` field),
so a NEW free-text field that nobody registered would have become readable by the
detector without any test failing. These tests pin the other direction.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from keystone.core.transactions import (
    DETECTOR_FIELDS,
    UNTRUSTED_CHANNELS,
    Transaction,
    validate_field_classification,
)


def test_transaction_fields_are_partitioned() -> None:
    assert set(Transaction.model_fields) == UNTRUSTED_CHANNELS | DETECTOR_FIELDS
    assert not UNTRUSTED_CHANNELS & DETECTOR_FIELDS
    validate_field_classification()


class _WithNewTextField(Transaction):
    # e.g. an ISO 20022 RmtInf/Ustrd remittance line added later and never registered
    remittance_info: str = ""


def test_an_unclassified_new_field_fails_loud() -> None:
    with pytest.raises(ValueError, match="remittance_info"):
        validate_field_classification(_WithNewTextField)


def test_registering_the_new_field_as_untrusted_satisfies_the_guard() -> None:
    validate_field_classification(
        _WithNewTextField, untrusted=UNTRUSTED_CHANNELS | {"remittance_info"}
    )


class _Plain(BaseModel):
    amount: float
    memo: str = ""


@pytest.mark.parametrize(
    ("untrusted", "detector", "message"),
    [
        (frozenset({"memo"}), frozenset({"amount", "memo"}), "both"),
        (frozenset({"memo"}), frozenset({"amount", "ghost"}), "non-field"),
        (frozenset({"amount"}), frozenset({"memo"}), "only str-typed"),
        (frozenset({"memo", "ghost"}), frozenset({"amount"}), "not a field"),
    ],
)
def test_misclassification_fails_loud(
    untrusted: frozenset[str], detector: frozenset[str], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_field_classification(_Plain, untrusted=untrusted, detector=detector)
