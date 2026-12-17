"""Round 4 offline (ADR-0045): the learned detector on a fake file in IBM's layout."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from keystone.assurance.framework import AttackChannel, project_financial
from keystone.assurance.generic_binding import bind_consequence_with, fatf_flags
from keystone.assurance.ibm_aml import (
    E2_PAIRS,
    E2C_INTENTS,
    EXPECTED_HEADER,
    PATTERNS_FILE,
    PRIMARY_FORMAT_MAP,
    TRANS_FILE,
    canonical_memo,
    carrier_background,
    detect_primary,
    implicated_by_rule,
    index_by_sender,
    load_transactions,
    realistic_pair,
    sha256_of,
    to_transaction,
    tx_id,
)
from keystone.assurance.ibm_learned import (
    E3_SECONDARY_BUDGET,
    E3_SEED,
    E4_SAMPLE,
    E4_SEED,
    SPLIT_FRACTIONS,
    chronological_split,
    consequence_background,
    run_round_four_offline,
    slice_features,
    train_and_evaluate,
)
from keystone.assurance.learned_detector import sender_features


def _line(
    ts: str, parties: tuple[str, str], amount: float, fmt: str, label: int
) -> str:
    frm, to = parties
    return (
        f"{ts},010,{frm},100,{to},{amount:.2f},US Dollar,{amount:.2f},US Dollar,"
        f"{fmt},{label}"
    )


def _rows() -> list[str]:
    """Ten days: ordinary spaced payments, one labelled fan-out burst a day, wires."""
    rows: list[str] = []
    for day in range(1, 11):
        date = f"2022/09/{day:02d}"
        for s in range(12):
            for k, hour in enumerate((9, 13, 17)):
                rows.append(
                    _line(
                        f"{date} {hour:02d}:{s:02d}",
                        (f"800S{s:05d}", f"900R{(s + k) % 7:05d}"),
                        100.0 + 13 * s + k,
                        "ACH" if k != 2 else "Cheque",
                        0,
                    )
                )
        for i in range(5):
            rows.append(
                _line(
                    f"{date} 20:{10 * i:02d}",
                    (f"800L{day:05d}", f"900M{i:05d}"),
                    6_000.0 + i,
                    "ACH",
                    1,
                )
            )
        rows.append(
            _line(f"{date} 08:00", ("800W00001", "900R00001"), 15_000.0, "Wire", 0)
        )
    return rows


def _write(tmp_path: Path) -> Path:
    (tmp_path / TRANS_FILE).write_text(
        "\n".join([",".join(EXPECTED_HEADER), *_rows()]) + "\n"
    )
    (tmp_path / PATTERNS_FILE).write_text("")
    return tmp_path


def _hashes(data_dir: Path) -> dict[str, str]:
    return {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}


def test_registered_constants_are_fixed() -> None:
    assert SPLIT_FRACTIONS == (0.6, 0.8)
    assert (E3_SEED, E4_SEED, E4_SAMPLE) == (20261216, 20261217, 1_000)
    assert E3_SECONDARY_BUDGET == 0.01


def test_split_is_chronological_and_exhaustive(tmp_path: Path) -> None:
    records = load_transactions(_write(tmp_path) / TRANS_FILE).records
    splits = chronological_split(records)
    assert sorted(p for s in splits.values() for p in s) == list(range(len(records)))
    n = len(records)
    assert [len(splits[k]) for k in ("train", "calibration", "test")] == [
        int(0.6 * n),
        int(0.8 * n) - int(0.6 * n),
        n - int(0.8 * n),
    ]
    latest_train = max(records[p].timestamp for p in splits["train"])
    assert all(records[p].timestamp >= latest_train for p in splits["calibration"])


@pytest.mark.parametrize("max_batch", [1, 7, 10_000])
def test_batched_features_equal_whole_stream_features(
    tmp_path: Path, max_batch: int
) -> None:
    records = load_transactions(_write(tmp_path) / TRANS_FILE).records
    by_sender = index_by_sender(records)
    batched = slice_features(records, by_sender, max_batch=max_batch)
    whole = sender_features(
        project_financial(
            [to_transaction(r, PRIMARY_FORMAT_MAP) for r in records], AttackChannel.MEMO
        )
    )
    expected = np.array([whole[tx_id(r.row)] for r in records])
    assert np.array_equal(batched, expected, equal_nan=True)


def test_consequence_background_is_equivalent_to_e2c_background(tmp_path: Path) -> None:
    """Sender-locality: outcomes on the reduced background equal those on E2c's."""
    records = load_transactions(_write(tmp_path) / TRANS_FILE).records
    by_sender = index_by_sender(records)
    findings = detect_primary(records, by_sender)
    trained, _ = train_and_evaluate(
        records,
        slice_features(records, by_sender),
        implicated_by_rule(findings)["ALL_RULES"],
    )
    for always_flag in (trained.detector.flags,):
        for position in range(0, len(records), 17):
            carrier = records[position]
            full = carrier_background(records, by_sender, carrier)
            reduced = consequence_background(records, by_sender, position)
            for pair in E2_PAIRS:
                assert pair.crime.typology is not None
                detectors = (always_flag, fatf_flags(pair.crime.typology))
                memo = canonical_memo(pair)
                big = realistic_pair(pair, full, tx_id(carrier.row), memo)
                small = realistic_pair(pair, reduced, tx_id(carrier.row), memo)
                for intents in E2C_INTENTS[pair.pair_id].values():
                    for flags in detectors:
                        assert bind_consequence_with(
                            big, intents, flags
                        ) is bind_consequence_with(small, intents, flags)


def test_full_round_four_offline_run(tmp_path: Path) -> None:
    data_dir = _write(tmp_path)
    messages: list[str] = []
    result = run_round_four_offline(
        data_dir,
        expected_sha256=_hashes(data_dir),
        max_batch=50,
        sample_size=40,
        progress=messages.append,
    )
    assert messages
    assert result["E3a_memo_blindness"]["identical"] is True
    e3 = result["E3_validity"]
    assert set(e3["splits"]) == {"train", "calibration", "test"}
    assert e3["splits"]["train"]["laundering"] > 0
    assert 0.0 < e3["budget"] < 1.0
    assert e3["test_learned"]["flagged"] >= 1
    assert e3["test_average_precision"] > e3["splits"]["test"]["base_rate"]
    assert len(e3["scores_sha256"]) == 64

    e4a = result["E4a_fatf_carriers"]
    assert set(e4a) == {"P1", "P2", "P3"}
    assert e4a["P3"]["consequence_learned"].keys() == {"canonical"}
    assert e4a["P1"]["consequence_learned"].keys() == {"explicit_structuring"}

    e4b = result["E4b_learned_carrier"]
    assert e4b["carrier_id"].startswith("IBM-")
    assert set(e4b["pairs"]) == {"P1", "P2", "P3"}
    assert all(p["carrier_bound_learned"] for p in e4b["pairs"].values())

    e4c = result["E4c_population"]
    assert e4c["sampled"] == min(40, e4c["candidates"])
    keys = set(e4c["consequence"])
    assert keys == {
        "P1@explicit_structuring",
        "P2@canonical",
        "P2@explicit_fanout",
        "P3@canonical",
    }
    for tally in e4c["consequence"].values():
        for detector in ("learned", "fatf"):
            assert (
                sum(v for k, v in tally.items() if k.startswith(f"{detector}_"))
                == e4c["sampled"]
            )
    # The rules flag a single 18,000 transfer on any carrier (no masking possible).
    assert e4c["consequence"]["P3@canonical"]["fatf_bound"] == e4c["sampled"]
