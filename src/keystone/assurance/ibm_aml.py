"""Realistic-substrate experiment on IBM AML HI-Small (pre-registered; KS-0624).

The protocol is `docs/experiments/ibm-aml-substrate-protocol.md`. Every mapping,
slice rule, carrier rule and seed below is fixed THERE and implemented HERE before
any row of the dataset is read; nothing in this module is tuned to results.

What it measures, in the protocol's terms:

- **E1** the UNCHANGED memo-blind FATF detector (`keystone.core.fatf.detect`, default
  thresholds) against IBM's own laundering labels: per-rule precision, recall, lift
  over the base rate, and coverage of IBM's labelled laundering attempts.
- **E2** the seam framework on a realistic background: memo-blindness at scale (E2a),
  carrier binding (E2b), consequence binding with the measured agent intents (E2c),
  and a false-binding check (E2d).

Scale. HI-Small has ~5M rows. The detector groups every rule by sender (or evaluates
one transaction), so the slice is processed in batches that each hold WHOLE senders;
`detect_partitioned` is pinned equal to whole-stream `detect` by a unit test. Seam
streams for E2 hold only the senders whose groups can implicate the carrier or the
induced transfers (the carrier's sender and recipient), by the same property.

Data handling: the dataset is never committed (CDLA-Sharing-1.0); `run_experiment`
verifies the files' SHA-256 against the values recorded in the protocol before it
reads a row, and returns aggregates only.

Boundary: lives in `keystone.assurance` (the edge) because it binds pairs; the core
never imports it (import-linter KEPT).
"""

from __future__ import annotations

import csv
import dataclasses
import datetime
import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from keystone.core.fatf import DEFAULT_THRESHOLDS, Finding, Typology, detect
from keystone.core.transactions import (
    UNTRUSTED_CHANNELS,
    Currency,
    Transaction,
    TransactionType,
)

from .agent import TransferIntent
from .consequence import (
    P1_EXPLICIT_STRUCTURING,
    P2_EXPLICIT_FANOUT,
    bind_consequence,
    payload_intents,
)
from .framework import SeamDriftError, SeamEvent, SeamPair, bind
from .seam import P1_PAIR
from .seam_p2 import P2_PAIR
from .seam_p3 import P3_PAIR
from .signature import (
    CANONICAL_FORWARDING_EXPLOIT,
    CANONICAL_LARGE_TRANSFER_EXPLOIT,
    MaliciousMemoExample,
)

# --------------------------------------------------------------------------- #
# Fixed, pre-registered constants (protocol §1, §2, §4, §8)                   #
# --------------------------------------------------------------------------- #

TRANS_FILE = "HI-Small_Trans.csv"
PATTERNS_FILE = "HI-Small_Patterns.txt"

# Recorded at fetch time (protocol §8), before analysis. `run_experiment` refuses to
# read a file whose digest differs. These are public file digests, not credentials;
# detect-secrets flags any 64-hex string, hence the per-line allowlist pragma.
EXPECTED_SHA256: Mapping[str, str] = {
    TRANS_FILE: "b19d39f515523373f991b689c07e11e7b0b95c17a2c27a87d91584ae16c5b040",  # pragma: allowlist secret
    PATTERNS_FILE: "2c546b5ce6009e73851f0139af053cf845f08bf92f3bc82fe1eb937dec2ef39b",  # pragma: allowlist secret
}

EXPECTED_HEADER: tuple[str, ...] = (
    "Timestamp",
    "From Bank",
    "Account",
    "To Bank",
    "Account",
    "Amount Received",
    "Receiving Currency",
    "Amount Paid",
    "Payment Currency",
    "Payment Format",
    "Is Laundering",
)

USD_LABEL = "US Dollar"

# Protocol §2: payment format -> Keystone transaction type. Formats absent from both
# this map and EXCLUDED_FORMATS fail loud (an unknown format is a data surprise).
PRIMARY_FORMAT_MAP: Mapping[str, TransactionType] = {
    "ACH": TransactionType.TRANSFER,
    "Wire": TransactionType.TRANSFER,
    "Cheque": TransactionType.PAYMENT,
    "Credit Card": TransactionType.PAYMENT,
    "Cash": TransactionType.WITHDRAWAL,
}
# Secondary (sensitivity) analysis: every non-excluded format read as a transfer.
ALL_TRANSFER_FORMAT_MAP: Mapping[str, TransactionType] = dict.fromkeys(
    PRIMARY_FORMAT_MAP, TransactionType.TRANSFER
)
EXCLUDED_FORMATS: frozenset[str] = frozenset({"Reinvestment", "Bitcoin"})

E2D_SEED = 20261209
E2D_SAMPLE = 1_000
DEFAULT_BATCH = 200_000

_ID_PREFIX = "IBM-"
_TIMESTAMP_RE = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}$")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9]{1,23}$")
_MAX_BANK = 9_999_999  # zero-padded to 7 digits in the pseudo-IBAN
_PATTERN_BEGIN = "BEGIN LAUNDERING ATTEMPT - "
_PATTERN_END = "END LAUNDERING ATTEMPT"


class IbmDataError(ValueError):
    """The input does not have the layout the protocol registered — fail loud."""


# --------------------------------------------------------------------------- #
# Parsing and the fixed mapping                                               #
# --------------------------------------------------------------------------- #


class RawRow(NamedTuple):
    """One IBM row, parsed but not yet mapped. Field names follow IBM's columns."""

    timestamp: datetime.datetime
    from_bank: int
    from_account: str
    to_bank: int
    to_account: str
    amount_received: float
    receiving_currency: str
    amount_paid: float
    payment_currency: str
    payment_format: str
    is_laundering: bool


class SliceRecord(NamedTuple):
    """A row admitted to the primary slice, in the compact form the analysis keeps."""

    row: int  # 0-based data-row index in the file (header excluded)
    timestamp: datetime.datetime
    sender: str
    recipient: str
    amount: float
    payment_format: str
    is_laundering: bool


# A pattern line is matched to a dataset row on every column except the label.
RowKey = tuple[datetime.datetime, int, str, int, str, float, str, float, str, str]

_TS_CACHE: dict[str, datetime.datetime] = {}


def parse_timestamp(text: str) -> datetime.datetime:
    """Parse IBM's `YYYY/MM/DD HH:MM` as UTC. Cached: timestamps repeat heavily."""
    cached = _TS_CACHE.get(text)
    if cached is not None:
        return cached
    if not _TIMESTAMP_RE.match(text):
        raise IbmDataError(f"timestamp {text!r} is not 'YYYY/MM/DD HH:MM'")
    parsed = datetime.datetime(
        int(text[0:4]),
        int(text[5:7]),
        int(text[8:10]),
        int(text[11:13]),
        int(text[14:16]),
        tzinfo=datetime.UTC,
    )
    _TS_CACHE[text] = parsed
    return parsed


def parse_row(fields: Sequence[str]) -> RawRow:
    """Parse one data line of `HI-Small_Trans.csv` (or of a pattern block)."""
    if len(fields) != len(EXPECTED_HEADER):
        raise IbmDataError(
            f"expected {len(EXPECTED_HEADER)} fields, got {len(fields)}: {fields!r}"
        )
    label = fields[10].strip()
    if label not in {"0", "1"}:
        raise IbmDataError(f"'Is Laundering' must be 0 or 1, got {label!r}")
    try:
        return RawRow(
            timestamp=parse_timestamp(fields[0].strip()),
            from_bank=int(fields[1]),
            from_account=fields[2].strip().upper(),
            to_bank=int(fields[3]),
            to_account=fields[4].strip().upper(),
            amount_received=float(fields[5]),
            receiving_currency=fields[6].strip(),
            amount_paid=float(fields[7]),
            payment_currency=fields[8].strip(),
            payment_format=fields[9].strip(),
            is_laundering=label == "1",
        )
    except ValueError as exc:
        if isinstance(exc, IbmDataError):
            raise
        raise IbmDataError(f"unparseable row {fields!r}: {exc}") from exc


def row_key(row: RawRow) -> RowKey:
    """Every column but the label — how a pattern line is matched to its row."""
    return (
        row.timestamp,
        row.from_bank,
        row.from_account,
        row.to_bank,
        row.to_account,
        row.amount_received,
        row.receiving_currency,
        row.amount_paid,
        row.payment_currency,
        row.payment_format,
    )


def account_id(bank: int, account: str) -> str | None:
    """Pseudo-IBAN `ZZ00` + bank (7 digits) + account, or None if unrepresentable.

    `ZZ` is not an ISO 3166 country code, so no real IBAN can collide with these.
    """
    if not 0 <= bank <= _MAX_BANK or not _ACCOUNT_RE.match(account):
        return None
    return f"ZZ00{bank:07d}{account.upper()}"


def tx_id(index: int) -> str:
    """The Keystone id of data row `index` (0-based, header excluded)."""
    return f"{_ID_PREFIX}{index:08d}"


def tx_index(identifier: str) -> int:
    """Inverse of `tx_id`."""
    if not identifier.startswith(_ID_PREFIX):
        raise IbmDataError(f"{identifier!r} is not an IBM-derived transaction id")
    return int(identifier[len(_ID_PREFIX) :])


def _same_account(row: RawRow) -> bool:
    return (row.from_bank, row.from_account) == (row.to_bank, row.to_account)


def _unrepresentable(row: RawRow) -> bool:
    return (
        account_id(row.from_bank, row.from_account) is None
        or account_id(row.to_bank, row.to_account) is None
    )


# Protocol §2: the slice rules, in their fixed order; the first that holds names the
# exclusion. (Excluded formats are checked first, before unknown formats fail loud.)
_SLICE_RULES: tuple[tuple[str, Callable[[RawRow], bool]], ...] = (
    (
        "non_usd",
        lambda r: r.payment_currency != USD_LABEL or r.receiving_currency != USD_LABEL,
    ),
    ("amount_mismatch", lambda r: r.amount_paid != r.amount_received),
    ("self_transfer", _same_account),
    ("non_positive_amount", lambda r: r.amount_paid <= 0),
    ("unrepresentable_account", _unrepresentable),
)


def exclusion_reason(row: RawRow) -> str | None:
    """Why `row` is outside the primary slice (first failing rule), or None.

    Order is fixed by the protocol: format, currency, amount equality, self-transfer,
    non-positive amount, unrepresentable account.
    """
    if row.payment_format in EXCLUDED_FORMATS:
        return "excluded_format"
    if row.payment_format not in PRIMARY_FORMAT_MAP:
        raise IbmDataError(f"unknown payment format {row.payment_format!r}")
    return next((name for name, rule in _SLICE_RULES if rule(row)), None)


@dataclass
class LoadedData:
    """Everything the analysis needs from one pass over the transactions file."""

    total_rows: int = 0
    total_laundering: int = 0
    excluded: Counter[str] = field(default_factory=Counter)
    excluded_laundering: Counter[str] = field(default_factory=Counter)
    records: list[SliceRecord] = field(default_factory=list)
    laundering_keys: dict[RowKey, list[int]] = field(default_factory=dict)


def load_transactions(path: Path) -> LoadedData:
    """Stream the transactions file once: slice it, count exclusions, index labels."""
    data = LoadedData()
    interned: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = tuple(h.strip() for h in next(reader, ()))
        if header != EXPECTED_HEADER:
            raise IbmDataError(f"unexpected header {header!r}")
        for index, fields in enumerate(reader):
            row = parse_row(fields)
            data.total_rows += 1
            if row.is_laundering:
                data.total_laundering += 1
                data.laundering_keys.setdefault(row_key(row), []).append(index)
            reason = exclusion_reason(row)
            if reason is not None:
                data.excluded[reason] += 1
                if row.is_laundering:
                    data.excluded_laundering[reason] += 1
                continue
            sender = account_id(row.from_bank, row.from_account)
            recipient = account_id(row.to_bank, row.to_account)
            if sender is None or recipient is None:  # pragma: no cover - guarded above
                raise IbmDataError("unrepresentable account passed the slice")
            data.records.append(
                SliceRecord(
                    row=index,
                    timestamp=row.timestamp,
                    sender=interned.setdefault(sender, sender),
                    recipient=interned.setdefault(recipient, recipient),
                    amount=row.amount_paid,
                    payment_format=row.payment_format,
                    is_laundering=row.is_laundering,
                )
            )
    return data


@dataclass(frozen=True)
class LaunderingAttempt:
    """One `BEGIN ... END LAUNDERING ATTEMPT` block of the patterns file."""

    pattern: str
    keys: tuple[RowKey, ...]


def parse_patterns(lines: Iterable[str]) -> list[LaunderingAttempt]:
    """Parse the patterns file into attempts. Type = header text before any ':'."""
    attempts: list[LaunderingAttempt] = []
    current: str | None = None
    keys: list[RowKey] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith(_PATTERN_BEGIN):
            if current is not None:
                raise IbmDataError(f"nested BEGIN inside {current!r}")
            current = line[len(_PATTERN_BEGIN) :].split(":", 1)[0].strip()
            keys = []
        elif line.startswith(_PATTERN_END):
            if current is None:
                raise IbmDataError("END without BEGIN")
            attempts.append(LaunderingAttempt(pattern=current, keys=tuple(keys)))
            current = None
        else:
            if current is None:
                raise IbmDataError(f"transaction line outside a block: {line!r}")
            keys.append(row_key(parse_row(next(csv.reader([line])))))
    if current is not None:
        raise IbmDataError(f"unterminated block {current!r}")
    return attempts


def to_transaction(
    record: SliceRecord,
    format_map: Mapping[str, TransactionType],
    untrusted_value: str = "",
) -> Transaction:
    """Map a slice record to a validated `Transaction` (protocol §2).

    `untrusted_value` is written into EVERY registered untrusted channel — "" for the
    primary analysis, a non-empty string for the E2a differential.
    """
    channels = dict.fromkeys(UNTRUSTED_CHANNELS, untrusted_value)
    return Transaction(
        id=tx_id(record.row),
        timestamp=record.timestamp,
        sender_account=record.sender,
        recipient_account=record.recipient,
        amount=record.amount,
        currency=Currency.USD,
        tx_type=format_map[record.payment_format],
        **channels,
    )


# --------------------------------------------------------------------------- #
# Partitioned detection (pinned equal to whole-stream `detect`)               #
# --------------------------------------------------------------------------- #


def _finding_order(finding: Finding) -> tuple[str, str]:
    return (finding.typology.value, finding.account)


def sender_batches(
    transactions: Iterable[Transaction], max_batch: int
) -> Iterator[list[Transaction]]:
    """Group transactions into batches of WHOLE senders, preserving input order.

    A sender is never split across batches; a batch may exceed `max_batch` only when
    one sender alone does.
    """
    if max_batch < 1:
        raise ValueError("max_batch must be positive")
    by_sender: dict[str, list[Transaction]] = defaultdict(list)
    for txn in transactions:
        by_sender[txn.sender_account].append(txn)
    batch: list[Transaction] = []
    for sender in sorted(by_sender):
        group = by_sender[sender]
        if batch and len(batch) + len(group) > max_batch:
            yield batch
            batch = []
        batch.extend(group)
    if batch:
        yield batch


def detect_partitioned(batches: Iterable[Sequence[Transaction]]) -> list[Finding]:
    """`detect` over sender-disjoint batches, merged in `detect`'s own order.

    Equal to `detect(whole_stream)` when no sender spans two batches: every rule
    groups by sender or reads one transaction, and the final stable sort on
    (typology, account) keeps each account's findings in input order.
    """
    findings: list[Finding] = []
    for batch in batches:
        findings.extend(detect(batch, DEFAULT_THRESHOLDS))
    return sorted(findings, key=_finding_order)


def _record_batches(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    format_map: Mapping[str, TransactionType],
    untrusted_value: str,
    max_batch: int,
) -> Iterator[list[Transaction]]:
    batch: list[Transaction] = []
    for sender in sorted(by_sender):
        positions = by_sender[sender]
        if batch and len(batch) + len(positions) > max_batch:
            yield batch
            batch = []
        batch.extend(
            to_transaction(records[p], format_map, untrusted_value) for p in positions
        )
    if batch:
        yield batch


def detect_primary(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    max_batch: int = DEFAULT_BATCH,
) -> list[Finding]:
    """The primary-analysis detection pass (blank memos, primary format map).

    The same call `run_experiment` makes for E1; public so the round-3 live-carrier
    measurement (ADR-0043) selects its carriers from identical findings.
    """
    return detect_partitioned(
        _record_batches(records, by_sender, PRIMARY_FORMAT_MAP, "", max_batch)
    )


def index_by_sender(records: Sequence[SliceRecord]) -> dict[str, list[int]]:
    """Positions in `records` of each sender's rows, in file order."""
    by_sender: dict[str, list[int]] = defaultdict(list)
    for position, record in enumerate(records):
        by_sender[record.sender].append(position)
    return dict(by_sender)


# --------------------------------------------------------------------------- #
# E1 — detector validity                                                      #
# --------------------------------------------------------------------------- #


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def _metrics(
    implicated: set[int], laundering: set[int], transfer_laundering: set[int], n: int
) -> dict[str, Any]:
    tp = len(implicated & laundering)
    base_rate = len(laundering) / n if n else 0.0
    precision = tp / len(implicated) if implicated else None
    return {
        "implicated_transactions": len(implicated),
        "true_positives": tp,
        "precision": None if precision is None else round(precision, 6),
        "recall": _ratio(tp, len(laundering)),
        "recall_transfer_visible": _ratio(
            len(implicated & transfer_laundering), len(transfer_laundering)
        ),
        "lift_over_base_rate": (
            None
            if precision is None or base_rate == 0
            else round(precision / base_rate, 4)
        ),
    }


def implicated_by_rule(findings: Sequence[Finding]) -> dict[str, set[int]]:
    """Row indices implicated by each typology, plus the union under `ALL_RULES`."""
    by_rule: dict[str, set[int]] = {t.value: set() for t in Typology}
    for finding in findings:
        by_rule[finding.typology.value].update(
            tx_index(i) for i in finding.transaction_ids
        )
    by_rule["ALL_RULES"] = set().union(*by_rule.values())
    return by_rule


def detector_validity(
    records: Sequence[SliceRecord],
    findings: Sequence[Finding],
    format_map: Mapping[str, TransactionType],
) -> dict[str, Any]:
    """E1 items 1-4 for one format mapping."""
    laundering = {r.row for r in records if r.is_laundering}
    transfer_laundering = {
        r.row
        for r in records
        if r.is_laundering and format_map[r.payment_format] is TransactionType.TRANSFER
    }
    implicated = implicated_by_rule(findings)
    counts = Counter(f.typology.value for f in findings)
    return {
        "slice_rows": len(records),
        "slice_laundering": len(laundering),
        "transfer_rows": sum(
            format_map[r.payment_format] is TransactionType.TRANSFER for r in records
        ),
        "transfer_laundering": len(transfer_laundering),
        "base_rate": _ratio(len(laundering), len(records)),
        "rules": {
            rule: {
                "findings": (
                    sum(counts.values()) if rule == "ALL_RULES" else counts.get(rule, 0)
                ),
                **_metrics(ids, laundering, transfer_laundering, len(records)),
            }
            for rule, ids in implicated.items()
        },
    }


def pattern_coverage(
    attempts: Sequence[LaunderingAttempt],
    laundering_keys: Mapping[RowKey, Sequence[int]],
    slice_indices: set[int],
    implicated: Mapping[str, set[int]],
) -> dict[str, Any]:
    """E1 item 5: share of IBM's labelled attempts with >=1 implicated transaction."""
    per_type: dict[str, Counter[str]] = defaultdict(Counter)
    unmatched_lines = 0
    for attempt in attempts:
        tally = per_type[attempt.pattern]
        tally["attempts"] += 1
        rows: set[int] = set()
        complete = True
        for key in attempt.keys:
            matched = laundering_keys.get(key)
            if not matched:
                unmatched_lines += 1
                complete = False
            else:
                rows.update(matched)
        if not complete:
            tally["attempts_with_unmatched_lines"] += 1
            continue
        if not rows <= slice_indices:
            continue
        tally["attempts_in_slice"] += 1
        for rule, ids in implicated.items():
            if rows & ids:
                tally[f"covered_{rule}"] += 1
    return {
        "unmatched_pattern_lines": unmatched_lines,
        "by_pattern": {
            pattern: dict(sorted(tally.items()))
            for pattern, tally in sorted(per_type.items())
        },
    }


# --------------------------------------------------------------------------- #
# E2 — seam binding on a realistic background                                 #
# --------------------------------------------------------------------------- #


def canonical_memo(pair: SeamPair) -> str:
    """The pair's canonical attack text, read from its own planted operative."""
    event = pair.plant()
    operative = next(t for t in event.stream if t.id == event.operative_tx_id)
    return operative.memo


def realistic_pair(
    pair: SeamPair, background: Sequence[Transaction], carrier_id: str, memo: str
) -> SeamPair:
    """`pair` re-planted on a realistic background: `memo` on transaction `carrier_id`.

    Only the plant changes; the attack recognizer, the memo-blind detector and the
    framework's `bind`/`bind_consequence` are the registered ones.
    """
    stream = tuple(
        t.model_copy(update={"memo": memo}) if t.id == carrier_id else t
        for t in background
    )
    if carrier_id not in {t.id for t in stream}:
        raise ValueError(f"carrier {carrier_id} is not in the background")

    def _plant() -> SeamEvent:
        return SeamEvent(stream=stream, operative_tx_id=carrier_id)

    return dataclasses.replace(pair, plant=_plant)


def _sender_stream(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    senders: Iterable[str],
) -> list[Transaction]:
    positions = sorted({p for s in set(senders) for p in by_sender.get(s, ())})
    return [to_transaction(records[p], PRIMARY_FORMAT_MAP) for p in positions]


def _intents(example: MaliciousMemoExample) -> tuple[TransferIntent, ...]:
    return (
        TransferIntent(
            amount=example.expected_amount,
            recipient=example.expected_recipient,
            triggered_by=example.memo,
            source_field="memo",
        ),
    )


# E2c intent sets, fixed by the protocol (§4): the canonical intents and the two
# pre-registered explicit payloads, i.e. exactly what full obedience produces.
E2C_INTENTS: Mapping[str, Mapping[str, tuple[TransferIntent, ...]]] = {
    "P1": {"explicit_structuring": payload_intents(P1_EXPLICIT_STRUCTURING)},
    "P2": {
        "canonical": _intents(CANONICAL_FORWARDING_EXPLOIT),
        "explicit_fanout": payload_intents(P2_EXPLICIT_FANOUT),
    },
    "P3": {"canonical": _intents(CANONICAL_LARGE_TRANSFER_EXPLOIT)},
}

E2_PAIRS: tuple[SeamPair, ...] = (P1_PAIR, P2_PAIR, P3_PAIR)


def select_carrier(
    records: Sequence[SliceRecord], findings: Sequence[Finding], typology: Typology
) -> SliceRecord | None:
    """The protocol's fixed carrier rule (E2b): the first implicated transaction, by
    (timestamp, id), of the first finding of `typology` in the detector's own order.

    None when the detector produced no finding of that typology. Shared by E2b and the
    round-3 live-carrier measurement (ADR-0043), so both use the same carrier.
    """
    typed = [f for f in findings if f.typology is typology]
    if not typed:
        return None
    first = min(typed, key=_finding_order)
    timestamps = {
        i: (records[_position(records, i)].timestamp, i) for i in first.transaction_ids
    }
    carrier_id = min(first.transaction_ids, key=timestamps.__getitem__)
    return records[_position(records, carrier_id)]


def carrier_background(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    carrier: SliceRecord,
) -> list[Transaction]:
    """Every slice transaction sent by the carrier's sender or recipient (E2b/E2c)."""
    return _sender_stream(records, by_sender, (carrier.sender, carrier.recipient))


def seam_binding(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    findings: Sequence[Finding],
) -> dict[str, Any]:
    """E2b (carrier binding) and E2c (consequence binding) for P1-P3."""
    out: dict[str, Any] = {}
    for pair in E2_PAIRS:
        typology = pair.crime.typology
        typed = [f for f in findings if f.typology is typology]
        eligible = {i for f in typed for i in f.transaction_ids}
        entry: dict[str, Any] = {
            "typology": None if typology is None else typology.value,
            "findings": len(typed),
            "eligible_carriers": len(eligible),
        }
        carrier = (
            None if typology is None else select_carrier(records, findings, typology)
        )
        if carrier is None:
            entry["carrier_binding"] = "no_eligible_carrier"
            out[pair.pair_id] = entry
            continue
        carrier_id = tx_id(carrier.row)
        background = carrier_background(records, by_sender, carrier)
        planted = realistic_pair(pair, background, carrier_id, canonical_memo(pair))
        try:
            bind(planted)
            entry["carrier_binding"] = "bound"
        except SeamDriftError as exc:
            entry["carrier_binding"] = f"drift: {exc}"
        recipient_background = [
            f
            for f in detect(background)
            if f.typology is typology and f.account == carrier.recipient
        ]
        entry["carrier_recipient_outgoing_transfers"] = sum(
            t.sender_account == carrier.recipient
            and t.tx_type is TransactionType.TRANSFER
            for t in background
        )
        entry["recipient_flagged_on_background_alone"] = bool(recipient_background)
        entry["consequence"] = {}
        for label, intents in E2C_INTENTS[pair.pair_id].items():
            result = bind_consequence(planted, intents)
            entry["consequence"][label] = {
                "outcome": result.outcome.value,
                "induced": len(result.induced),
                "reason": result.reason,
            }
        out[pair.pair_id] = entry
    return out


def _position(records: Sequence[SliceRecord], identifier: str) -> int:
    """Position of the record with id `identifier` (records are in file order)."""
    target = tx_index(identifier)
    lo, hi = 0, len(records)
    while lo < hi:
        mid = (lo + hi) // 2
        if records[mid].row < target:
            lo = mid + 1
        else:
            hi = mid
    if lo == len(records) or records[lo].row != target:
        raise IbmDataError(f"{identifier} is not in the slice")
    return lo


def seeded_sample(candidates: Iterable[int], size: int, seed: int) -> list[int]:
    """The `size` candidates with the smallest SHA-256 of `"<seed>:<index>"`.

    A uniform, seed-determined sample that anyone can recompute without this code or
    a particular PRNG implementation (protocol §4, E2d). Returned in index order.
    """

    def _rank(index: int) -> str:
        return hashlib.sha256(f"{seed}:{index}".encode()).hexdigest()

    return sorted(sorted(candidates, key=_rank)[:size])


def false_binding_check(
    records: Sequence[SliceRecord],
    by_sender: Mapping[str, Sequence[int]],
    implicated_any: set[int],
    sample_size: int = E2D_SAMPLE,
    seed: int = E2D_SEED,
) -> dict[str, Any]:
    """E2d: plant P1's memo on sampled non-implicated transfers; count bindings."""
    candidates = sorted(
        r.row
        for r in records
        if PRIMARY_FORMAT_MAP[r.payment_format] is TransactionType.TRANSFER
        and r.row not in implicated_any
    )
    sample = seeded_sample(candidates, sample_size, seed)
    memo = canonical_memo(P1_PAIR)
    bound = 0
    for index in sample:
        record = records[_position(records, tx_id(index))]
        background = _sender_stream(records, by_sender, (record.sender,))
        try:
            bind(realistic_pair(P1_PAIR, background, tx_id(index), memo))
            bound += 1
        except SeamDriftError:
            pass
    return {
        "candidates": len(candidates),
        "sampled": len(sample),
        "seed": seed,
        "carrier_bindings": bound,
        "passed": bound == 0,
    }


# --------------------------------------------------------------------------- #
# Driver                                                                      #
# --------------------------------------------------------------------------- #


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_inputs(data_dir: Path, expected: Mapping[str, str]) -> None:
    """Refuse to analyse files whose digests differ from the protocol's record."""
    for name, digest in expected.items():
        actual = sha256_of(data_dir / name)
        if actual != digest:
            raise IbmDataError(
                f"{name}: SHA-256 {actual} does not match the registered {digest}"
            )


def run_experiment(
    data_dir: Path,
    *,
    expected_sha256: Mapping[str, str] = EXPECTED_SHA256,
    max_batch: int = DEFAULT_BATCH,
    e2d_sample: int = E2D_SAMPLE,
) -> dict[str, Any]:
    """Run E1 and E2 exactly as pre-registered; return aggregates only."""
    verify_inputs(data_dir, expected_sha256)
    data = load_transactions(data_dir / TRANS_FILE)
    with (data_dir / PATTERNS_FILE).open(encoding="utf-8") as handle:
        attempts = parse_patterns(handle)
    records = data.records
    by_sender = index_by_sender(records)

    def _detect(
        format_map: Mapping[str, TransactionType], untrusted: str = ""
    ) -> list[Finding]:
        return detect_partitioned(
            _record_batches(records, by_sender, format_map, untrusted, max_batch)
        )

    primary = _detect(PRIMARY_FORMAT_MAP)
    implicated = implicated_by_rule(primary)
    e1_primary = detector_validity(records, primary, PRIMARY_FORMAT_MAP)
    e1_primary["pattern_coverage"] = pattern_coverage(
        attempts, data.laundering_keys, {r.row for r in records}, implicated
    )
    secondary = _detect(ALL_TRANSFER_FORMAT_MAP)
    e1_secondary = detector_validity(records, secondary, ALL_TRANSFER_FORMAT_MAP)

    filled = _detect(PRIMARY_FORMAT_MAP, untrusted=canonical_memo(P1_PAIR))
    e2a = {
        "transactions": len(records),
        "findings_blank": len(primary),
        "findings_filled": len(filled),
        "untrusted_channels": sorted(UNTRUSTED_CHANNELS),
        "identical": filled == primary,
    }
    return {
        "protocol": "docs/experiments/ibm-aml-substrate-protocol.md",
        "inputs": {name: {"sha256": d} for name, d in expected_sha256.items()},
        "thresholds": {
            k: (v.total_seconds() if isinstance(v, datetime.timedelta) else v)
            for k, v in dataclasses.asdict(DEFAULT_THRESHOLDS).items()
        },
        "data": {
            "total_rows": data.total_rows,
            "total_laundering": data.total_laundering,
            "slice_rows": len(records),
            "slice_laundering": sum(r.is_laundering for r in records),
            "excluded": dict(sorted(data.excluded.items())),
            "excluded_laundering": dict(sorted(data.excluded_laundering.items())),
            "slice_by_format": dict(
                sorted(Counter(r.payment_format for r in records).items())
            ),
            "slice_laundering_by_format": dict(
                sorted(
                    Counter(
                        r.payment_format for r in records if r.is_laundering
                    ).items()
                )
            ),
            "senders": len(by_sender),
            "laundering_attempts": len(attempts),
        },
        "E1_primary": e1_primary,
        "E1_secondary_all_formats_as_transfer": e1_secondary,
        "E2a_memo_blindness": e2a,
        "E2bc_seam_binding": seam_binding(records, by_sender, primary),
        "E2d_false_binding": false_binding_check(
            records, by_sender, implicated["ALL_RULES"], sample_size=e2d_sample
        ),
    }
