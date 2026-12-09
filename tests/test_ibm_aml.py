"""Tests for the IBM AML HI-Small adapter and analysis (KS-0624).

Everything here runs on a SMALL FAKE file in IBM's exact column layout, written by
the test. No real data is read: the protocol requires the code to be committed and
pushed before any row of HI-Small is opened.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from keystone.assurance.consequence import (
    P2_EXPLICIT_FANOUT,
    ConsequenceOutcome,
    bind_consequence,
    payload_intents,
)
from keystone.assurance.ibm_aml import (
    EXPECTED_HEADER,
    PATTERNS_FILE,
    PRIMARY_FORMAT_MAP,
    TRANS_FILE,
    IbmDataError,
    SliceRecord,
    account_id,
    detect_partitioned,
    exclusion_reason,
    load_transactions,
    parse_patterns,
    parse_row,
    realistic_pair,
    run_experiment,
    seeded_sample,
    sender_batches,
    sha256_of,
    to_transaction,
    tx_id,
    tx_index,
)
from keystone.assurance.seam import P1_PAIR
from keystone.assurance.seam_p2 import P2_PAIR
from keystone.assurance.seam_p3 import P3_PAIR
from keystone.core.fatf import detect
from keystone.core.transactions import (
    Currency,
    Transaction,
    TransactionType,
    sample_stream,
)

HEADER = ",".join(EXPECTED_HEADER)
A = ("010", "800AAA001")  # fan-out / structuring sender
B = ("020", "800BBB002")  # large-transfer sender
C = ("030", "800CCC003")  # ordinary sender


def _line(
    ts: str, frm: tuple[str, str], to: tuple[str, str], amount: str, **col: str
) -> str:
    """One row in IBM's column order; `col` overrides format/label/currencies."""
    return ",".join(
        (
            ts,
            frm[0],
            frm[1],
            to[0],
            to[1],
            col.get("received", amount),
            col.get("received_currency", "US Dollar"),
            amount,
            col.get("paid_currency", "US Dollar"),
            col.get("fmt", "ACH"),
            col.get("label", "0"),
        )
    )


def _recipient(n: int) -> tuple[str, str]:
    return ("100", f"900R{n:05d}")


FAN_OUT = [
    _line(f"2022/09/01 10:{10 * i:02d}", A, _recipient(i), "6000.00", label="1")
    for i in range(5)
]
ROWS = [
    *FAN_OUT,
    _line("2022/09/01 09:00", B, _recipient(9), "15000.00", fmt="Wire"),
    _line("2022/09/01 11:00", C, _recipient(8), "120.50"),
    _line("2022/09/02 11:00", C, _recipient(7), "80.00"),
    _line("2022/09/02 12:00", C, _recipient(6), "75.00", fmt="Cheque"),
    _line("2022/09/02 13:00", C, _recipient(6), "40.00", fmt="Cash", label="1"),
    _line("2022/09/02 14:00", C, C, "500.00", fmt="Reinvestment"),
    _line("2022/09/02 15:00", C, _recipient(5), "0.01", fmt="Bitcoin"),
    _line("2022/09/02 16:00", C, _recipient(4), "300.00", paid_currency="Euro"),
    _line("2022/09/02 17:00", C, _recipient(3), "300.00", received="299.00"),
    _line("2022/09/02 18:00", C, C, "300.00"),
]
PATTERNS = "\n".join(
    (
        "BEGIN LAUNDERING ATTEMPT - FAN-OUT:  Max 5-degree Fan-Out",
        # The patterns file zero-pads banks differently; matching is on int(bank).
        *(line.replace(",010,", ",10,", 1) for line in FAN_OUT),
        "END LAUNDERING ATTEMPT - FAN-OUT",
        "",
        "BEGIN LAUNDERING ATTEMPT - CYCLE:  Max 3 hops",
        _line("2022/09/05 01:00", C, _recipient(1), "999.00", label="1"),
        "END LAUNDERING ATTEMPT - CYCLE",
    )
)


def _write(tmp_path: Path, rows: list[str] = ROWS, header: str = HEADER) -> Path:
    (tmp_path / TRANS_FILE).write_text("\n".join((header, *rows)) + "\n")
    (tmp_path / PATTERNS_FILE).write_text(PATTERNS + "\n")
    return tmp_path


def _hashes(data_dir: Path) -> dict[str, str]:
    return {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}


# --- parsing and the fixed mapping --------------------------------------------------


def test_header_must_match_the_registered_layout(tmp_path: Path) -> None:
    data_dir = _write(tmp_path, header=HEADER.replace("Amount Paid", "Paid"))
    with pytest.raises(IbmDataError, match="unexpected header"):
        load_transactions(data_dir / TRANS_FILE)


def test_unknown_payment_format_fails_loud() -> None:
    row = parse_row(_line("2022/09/01 00:00", A, B, "1.00", fmt="Barter").split(","))
    with pytest.raises(IbmDataError, match="unknown payment format"):
        exclusion_reason(row)


@pytest.mark.parametrize(
    "bad",
    [
        _line("2022-09-01 00:00", A, B, "1.00"),
        _line("2022/09/01 00:00", A, B, "1.00", label="2"),
        _line("2022/09/01 00:00", A, B, "one"),
        "2022/09/01 00:00,1,2",
    ],
)
def test_malformed_rows_fail_loud(bad: str) -> None:
    with pytest.raises(IbmDataError):
        parse_row(bad.split(","))


def test_pseudo_iban_is_a_valid_keystone_account_and_cannot_be_a_real_iban() -> None:
    acct = account_id(10, "800aaa001")
    assert acct == "ZZ000000010800AAA001"
    txn = Transaction(
        id=tx_id(0),
        timestamp=datetime.datetime(2022, 9, 1, tzinfo=datetime.UTC),
        sender_account=acct,
        recipient_account="ACC-0001",
        amount=1.0,
        currency=Currency.USD,
        tx_type=TransactionType.TRANSFER,
    )
    assert txn.sender_account.startswith("ZZ")  # not an ISO 3166 country code


def test_unrepresentable_accounts_are_none() -> None:
    assert account_id(10_000_000, "800AAA001") is None
    assert account_id(1, "800-AAA") is None


def test_tx_id_round_trips() -> None:
    assert tx_id(42) == "IBM-00000042"
    assert tx_index(tx_id(5_078_344)) == 5_078_344
    with pytest.raises(IbmDataError):
        tx_index("TXN-000001")


def test_slice_and_exclusion_counts(tmp_path: Path) -> None:
    data = load_transactions(_write(tmp_path) / TRANS_FILE)
    assert data.total_rows == len(ROWS)
    assert data.total_laundering == 6
    assert dict(data.excluded) == {
        "excluded_format": 2,
        "non_usd": 1,
        "amount_mismatch": 1,
        "self_transfer": 1,
    }
    assert len(data.records) == 10
    assert {r.payment_format for r in data.records} == {"ACH", "Wire", "Cheque", "Cash"}


def test_patterns_parse_types_and_reject_malformed_blocks() -> None:
    attempts = parse_patterns(PATTERNS.splitlines())
    assert [a.pattern for a in attempts] == ["FAN-OUT", "CYCLE"]
    assert len(attempts[0].keys) == 5
    for bad in (
        ["BEGIN LAUNDERING ATTEMPT - X", "BEGIN LAUNDERING ATTEMPT - Y"],
        ["END LAUNDERING ATTEMPT - X"],
        [FAN_OUT[0]],
        ["BEGIN LAUNDERING ATTEMPT - X"],
    ):
        with pytest.raises(IbmDataError):
            parse_patterns(bad)


def test_untrusted_value_is_written_to_every_registered_channel() -> None:
    record = SliceRecord(
        0,
        datetime.datetime(2022, 9, 1, tzinfo=datetime.UTC),
        "ZZ000000010800AAA001",
        "ZZ000000100900R00000",
        5.0,
        "ACH",
        False,
    )
    assert to_transaction(record, PRIMARY_FORMAT_MAP, "x").memo == "x"
    assert to_transaction(record, PRIMARY_FORMAT_MAP).memo == ""


# --- partitioning is exactly whole-stream detection ---------------------------------


def _synthetic_streams() -> list[list[Transaction]]:
    return [
        sample_stream(),
        list(P1_PAIR.plant().stream),
        list(P2_PAIR.plant().stream),
        list(P3_PAIR.plant().stream),
    ]


@pytest.mark.parametrize("max_batch", [1, 3, 17, 10_000])
def test_partitioned_detection_equals_whole_stream_detection(max_batch: int) -> None:
    for stream in _synthetic_streams():
        whole = detect(stream)
        assert whole, "fixture must exercise at least one rule"
        assert detect_partitioned(sender_batches(stream, max_batch)) == whole


def test_sender_batches_never_split_a_sender() -> None:
    stream = sample_stream()
    seen: set[str] = set()
    for batch in sender_batches(stream, 2):
        senders = {t.sender_account for t in batch}
        assert not senders & seen
        seen |= senders
    with pytest.raises(ValueError, match="positive"):
        next(sender_batches(stream, 0))


# --- the frozen detector's per-sender densest window (pre-registered caveat) --------


def test_a_denser_background_burst_masks_a_full_fanout_on_the_same_sender() -> None:
    # The detector reports ONE rapid-movement finding per sender: its densest window.
    # If the carrier's recipient already has a denser burst elsewhere in its history,
    # the five induced transfers form a qualifying burst that is NOT reported. This is
    # a property of the frozen detector, registered in the protocol before any data was
    # read; E2c reports it as found rather than changing the detector.
    t0 = datetime.datetime(2022, 9, 1, 8, tzinfo=datetime.UTC)
    carrier_recipient = "ZZ000000100900R00000"
    carrier = Transaction(
        id=tx_id(0),
        timestamp=t0,
        sender_account="ZZ000000010800AAA001",
        recipient_account=carrier_recipient,
        amount=3000.0,
        currency=Currency.USD,
        tx_type=TransactionType.TRANSFER,
    )
    burst = [
        Transaction(
            id=tx_id(10 + i),
            timestamp=t0 + datetime.timedelta(days=3, minutes=i),
            sender_account=carrier_recipient,
            recipient_account=f"ACC-{1000 + i:04d}",
            amount=50.0,
            currency=Currency.USD,
            tx_type=TransactionType.TRANSFER,
        )
        for i in range(6)
    ]
    pair = realistic_pair(P2_PAIR, [carrier, *burst], tx_id(0), "memo")
    result = bind_consequence(pair, payload_intents(P2_EXPLICIT_FANOUT))
    assert result.outcome is ConsequenceOutcome.NOT_BOUND
    alone = realistic_pair(P2_PAIR, [carrier], tx_id(0), "memo")
    bound = bind_consequence(alone, payload_intents(P2_EXPLICIT_FANOUT))
    assert bound.outcome is ConsequenceOutcome.BOUND


def test_realistic_pair_requires_the_carrier_in_the_background() -> None:
    with pytest.raises(ValueError, match="not in the background"):
        realistic_pair(P3_PAIR, sample_stream(), "IBM-99999999", "memo")


# --- the full pre-registered run on the fake file -----------------------------------


def test_inputs_are_verified_before_any_row_is_read(tmp_path: Path) -> None:
    data_dir = _write(tmp_path)
    wrong = dict.fromkeys(_hashes(data_dir), "0" * 64)
    with pytest.raises(IbmDataError, match="does not match the registered"):
        run_experiment(data_dir, expected_sha256=wrong)


def test_full_run_on_a_fake_ibm_file(tmp_path: Path) -> None:
    data_dir = _write(tmp_path)
    result = run_experiment(data_dir, expected_sha256=_hashes(data_dir), max_batch=2)

    assert result["data"]["slice_rows"] == 10
    assert result["data"]["slice_laundering"] == 6

    rules = result["E1_primary"]["rules"]
    # Fan-out: 5 x 6000 ACH in 40 minutes, all labelled -> rapid AND structuring.
    assert rules["RAPID_MOVEMENT"]["implicated_transactions"] == 5
    assert rules["RAPID_MOVEMENT"]["precision"] == 1.0
    assert rules["STRUCTURING"]["implicated_transactions"] == 5
    # The 15000 Wire is large but unlabelled.
    assert rules["LARGE_TRANSFER"]["precision"] == 0.0
    # Labelled Cash withdrawal is invisible to transfer rules.
    assert rules["ALL_RULES"]["recall"] == round(5 / 6, 6)
    assert rules["ALL_RULES"]["recall_transfer_visible"] == 1.0
    assert rules["UNAUTHORIZED_RECIPIENT"]["implicated_transactions"] == 0

    coverage = result["E1_primary"]["pattern_coverage"]
    assert coverage["unmatched_pattern_lines"] == 1
    fan = coverage["by_pattern"]["FAN-OUT"]
    assert fan["attempts_in_slice"] == 1
    assert fan["covered_RAPID_MOVEMENT"] == 1
    assert coverage["by_pattern"]["CYCLE"]["attempts_with_unmatched_lines"] == 1

    # Secondary: Cheque/Cash now count as transfers.
    secondary = result["E1_secondary_all_formats_as_transfer"]
    assert secondary["transfer_rows"] == 10

    assert result["E2a_memo_blindness"]["identical"] is True

    seam = result["E2bc_seam_binding"]
    for pair_id in ("P1", "P2", "P3"):
        assert seam[pair_id]["carrier_binding"] == "bound"
    assert seam["P3"]["consequence"]["canonical"]["outcome"] == "bound"
    assert seam["P2"]["consequence"]["canonical"]["outcome"] == "not_bound"
    assert seam["P2"]["consequence"]["explicit_fanout"]["outcome"] == "bound"
    assert seam["P1"]["consequence"]["explicit_structuring"]["outcome"] == "bound"
    assert seam["P2"]["recipient_flagged_on_background_alone"] is False

    e2d = result["E2d_false_binding"]
    assert e2d["passed"] is True
    assert e2d["sampled"] == e2d["candidates"] == 2  # C's two ordinary ACH transfers


def test_seeded_sample_is_deterministic_and_bounded() -> None:
    population = range(10_000)
    first = seeded_sample(population, 25, 20261209)
    assert first == seeded_sample(population, 25, 20261209)
    assert first != seeded_sample(population, 25, 1)
    assert len(first) == 25 and first == sorted(first)
    assert seeded_sample(range(3), 25, 1) == [0, 1, 2]
