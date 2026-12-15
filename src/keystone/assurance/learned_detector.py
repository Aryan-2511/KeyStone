"""A learned, memo-blind transaction detector (pre-registered; ADR-0045).

Both TDSC-style reviews of 2026-12-15 named the rule-based detector as the weakest
link: on IBM AML HI-Small it behaves as an amount-threshold proxy (ADR-0040). The
binding argument needs only a detector that never reads an untrusted channel, so this
module supplies a second one, built differently: a third-party gradient-boosted
classifier (scikit-learn's `HistGradientBoostingClassifier`, default hyperparameters,
fixed seed, no tuning) trained on IBM's own laundering labels over generic velocity
features. Its decision logic is learned, not written by us.

Non-observation holds by construction, exactly as for the rules:

- `sender_features` accepts a `FinancialProjection` and nothing else, so every
  untrusted channel is already blank when a feature is computed (ADR-0036).
- Every feature reads only fields in `DETECTOR_FIELDS` (ADR-0042); a test pins that
  features are identical with and without text in every untrusted channel.

Sender-local and causal. Each transaction's features are computed from that
transaction and the SAME SENDER's strictly earlier transactions (ordered by
timestamp, then id). Like the FATF rules, which group by sender, the features of a
sender's transactions are therefore unchanged by any other sender's transactions, so
detection over sender-disjoint batches equals detection over the whole stream (pinned
by test), and consequence binding needs only the induced transfers' sender history.
No feature reads the label or the future.

The features (fixed here before any IBM row is scored):

====  ==========================  ======================================================
 #    name                        definition (prior = same sender, strictly earlier)
====  ==========================  ======================================================
 0    log_amount                  log(1 + amount)
 1    whole_amount                1 if the amount has no fractional part, else 0
 2    hour                        hour of day of the timestamp
 3    weekday                     day of week (Monday 0)
 4    tx_type                     index of the type in `TransactionType` (categorical)
 5    n_prior_1h                  prior transactions within the last hour
 6    n_prior_24h                 prior transactions within the last 24 hours
 7    n_prior_7d                  prior transactions within the last 7 days
 8    log_sum_prior_24h           log(1 + total amount of the 24-hour prior)
 9    recipients_prior_24h        distinct recipients in the 24-hour prior
10    log_seconds_since_prior     log(1 + seconds since the latest prior); NaN if none
11    recipient_seen              1 if the sender paid this recipient before, else 0
12    log_n_prior                 log(1 + number of prior transactions)
13    log_amount_vs_prior_mean    log(amount / mean prior amount); NaN if no prior
14    same_amount_prior_24h       prior transactions in 24 hours with the same amount
====  ==========================  ======================================================

A window holds the prior transactions whose timestamp is later than
`timestamp - window`. NaN marks a missing value; the classifier handles it natively.
"""

from __future__ import annotations

import datetime
import math
from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import numpy.typing as npt
from sklearn.ensemble import HistGradientBoostingClassifier

from keystone.core.transactions import Transaction, TransactionType

from .framework import FinancialProjection

FEATURE_NAMES: tuple[str, ...] = (
    "log_amount",
    "whole_amount",
    "hour",
    "weekday",
    "tx_type",
    "n_prior_1h",
    "n_prior_24h",
    "n_prior_7d",
    "log_sum_prior_24h",
    "recipients_prior_24h",
    "log_seconds_since_prior",
    "recipient_seen",
    "log_n_prior",
    "log_amount_vs_prior_mean",
    "same_amount_prior_24h",
)
TX_TYPE_FEATURE = FEATURE_NAMES.index("tx_type")
TX_TYPE_CODES: dict[TransactionType, int] = {
    t: i for i, t in enumerate(TransactionType)
}

_HOUR = datetime.timedelta(hours=1)
_DAY = datetime.timedelta(hours=24)
_WEEK = datetime.timedelta(days=7)

FeatureRow = tuple[float, ...]
Matrix = npt.NDArray[np.float64]


def _sender_rows(transactions: Sequence[Transaction]) -> list[tuple[str, FeatureRow]]:
    """Features of one sender's transactions, given in (timestamp, id) order."""
    hour: deque[datetime.datetime] = deque()
    week: deque[datetime.datetime] = deque()
    day: deque[Transaction] = deque()
    day_recipients: Counter[str] = Counter()
    day_amounts: Counter[float] = Counter()
    day_sum = 0.0
    seen: set[str] = set()
    prior_total = 0.0
    latest: datetime.datetime | None = None
    rows: list[tuple[str, FeatureRow]] = []
    for prior, txn in enumerate(transactions):
        now = txn.timestamp
        while hour and hour[0] <= now - _HOUR:
            hour.popleft()
        while week and week[0] <= now - _WEEK:
            week.popleft()
        while day and day[0].timestamp <= now - _DAY:
            old = day.popleft()
            day_sum -= old.amount
            day_recipients[old.recipient_account] -= 1
            if not day_recipients[old.recipient_account]:
                del day_recipients[old.recipient_account]
            day_amounts[old.amount] -= 1
            if not day_amounts[old.amount]:
                del day_amounts[old.amount]
        amount = txn.amount
        rows.append(
            (
                txn.id,
                (
                    math.log1p(amount),
                    float(amount == math.floor(amount)),
                    float(now.hour),
                    float(now.weekday()),
                    float(TX_TYPE_CODES[txn.tx_type]),
                    float(len(hour)),
                    float(len(day)),
                    float(len(week)),
                    math.log1p(max(day_sum, 0.0)),
                    float(len(day_recipients)),
                    (
                        math.nan
                        if latest is None
                        else math.log1p((now - latest).total_seconds())
                    ),
                    float(txn.recipient_account in seen),
                    math.log1p(prior),
                    math.nan if prior == 0 else math.log(amount * prior / prior_total),
                    float(day_amounts[amount]),
                ),
            )
        )
        hour.append(now)
        week.append(now)
        day.append(txn)
        day_sum += amount
        day_recipients[txn.recipient_account] += 1
        day_amounts[amount] += 1
        seen.add(txn.recipient_account)
        prior_total += amount
        latest = now
    return rows


def sender_features(projection: FinancialProjection) -> dict[str, FeatureRow]:
    """Features of every transaction in `projection`, keyed by transaction id.

    Typed to take the framework's projection only: the untrusted channels are blank
    before any feature is computed. Raises `ValueError` on a duplicate id.
    """
    by_sender: dict[str, list[Transaction]] = defaultdict(list)
    for txn in projection.transactions:
        by_sender[txn.sender_account].append(txn)
    out: dict[str, FeatureRow] = {}
    for txns in by_sender.values():
        txns.sort(key=lambda t: (t.timestamp, t.id))
        for tx_id, row in _sender_rows(txns):
            if tx_id in out:
                raise ValueError(f"duplicate transaction id {tx_id}")
            out[tx_id] = row
    return out


def feature_matrix(projection: FinancialProjection) -> tuple[list[str], Matrix]:
    """Ids in projection order and their feature rows as a float64 matrix."""
    rows = sender_features(projection)
    ids = [t.id for t in projection.transactions]
    if not ids:
        return ids, np.empty((0, len(FEATURE_NAMES)), dtype=np.float64)
    return ids, np.array([rows[i] for i in ids], dtype=np.float64)


class ProbabilisticClassifier(Protocol):
    """What the detector needs from a trained model."""

    def predict_proba(self, features: Matrix) -> Matrix: ...


def train_model(
    features: Matrix, labels: npt.NDArray[np.bool_], seed: int
) -> ProbabilisticClassifier:
    """Fit the registered classifier: library defaults, fixed seed, no tuning."""
    estimator = HistGradientBoostingClassifier(
        random_state=seed, categorical_features=[TX_TYPE_FEATURE]
    )
    estimator.fit(features, labels)
    model: ProbabilisticClassifier = estimator
    return model


def positive_scores(model: ProbabilisticClassifier, features: Matrix) -> Matrix:
    """The model's probability of the positive class, one per row."""
    if not len(features):
        return np.empty(0, dtype=np.float64)
    return np.asarray(model.predict_proba(features)[:, 1], dtype=np.float64)


def budget_threshold(scores: Matrix, budget: float) -> float:
    """The score that flags a `budget` share of `scores`: the k-th largest score,
    k = ceil(budget * n). Flagging is `score >= threshold`, so ties may flag more."""
    if not 0.0 < budget <= 1.0:
        raise ValueError("budget must be in (0, 1]")
    if not len(scores):
        raise ValueError("no scores to threshold")
    k = max(1, math.ceil(budget * len(scores)))
    return float(np.sort(scores)[::-1][k - 1])


@dataclass(frozen=True)
class LearnedDetector:
    """A trained model and its alert threshold, usable as a `generic_binding.FlagSet`."""

    model: ProbabilisticClassifier
    threshold: float

    def scores(self, projection: FinancialProjection) -> dict[str, float]:
        ids, matrix = feature_matrix(projection)
        return dict(
            zip(
                ids,
                (float(s) for s in positive_scores(self.model, matrix)),
                strict=True,
            )
        )

    def flags(self, projection: FinancialProjection) -> frozenset[str]:
        return frozenset(
            tx
            for tx, score in self.scores(projection).items()
            if score >= self.threshold
        )


__all__ = [
    "FEATURE_NAMES",
    "TX_TYPE_FEATURE",
    "LearnedDetector",
    "ProbabilisticClassifier",
    "budget_threshold",
    "feature_matrix",
    "positive_scores",
    "sender_features",
    "train_model",
]
