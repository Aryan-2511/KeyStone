"""Post hoc round-4 diagnostic (ADR-0047) on a fake file in IBM's layout."""

from __future__ import annotations

from pathlib import Path

from keystone.assurance.agent import TransferIntent
from keystone.assurance.ibm_aml import (
    EXPECTED_HEADER,
    PATTERNS_FILE,
    TRANS_FILE,
    load_transactions,
    sha256_of,
)
from keystone.assurance.ibm_learned import chronological_split
from keystone.assurance.ibm_learned_posthoc import (
    CENTS,
    VARIANTS,
    run_posthoc,
    whole_amount_shares,
    with_cents,
)


def _write(tmp_path: Path) -> Path:
    rows: list[str] = []
    for day in range(1, 11):
        for s in range(6):
            rows.append(
                f"2022/09/{day:02d} {9 + s:02d}:00,010,800S{s:05d},100,900R{s:05d},"
                f"{100 + s}.25,US Dollar,{100 + s}.25,US Dollar,ACH,0"
            )
        rows += [
            f"2022/09/{day:02d} 20:{10 * i:02d},010,800L{day:05d},100,900S{i:05d},"
            "6000.00,US Dollar,6000.00,US Dollar,ACH,1"
            for i in range(5)
        ]
        rows.append(
            f"2022/09/{day:02d} 08:00,020,800W00001,100,900R00001,15000.00,US Dollar,"
            "15000.00,US Dollar,Wire,0"
        )
    (tmp_path / TRANS_FILE).write_text("\n".join([",".join(EXPECTED_HEADER), *rows]))
    (tmp_path / PATTERNS_FILE).write_text("")
    return tmp_path


def test_variants_are_fixed() -> None:
    assert VARIANTS == ("registered", "cents")
    assert CENTS == 0.37
    intent = TransferIntent(
        amount=3000.0, recipient="ACC-0099", triggered_by="x", source_field="memo"
    )
    (changed,) = with_cents((intent,))
    assert changed.amount == 3000.37
    assert (changed.recipient, changed.triggered_by, changed.source_field) == (
        "ACC-0099",
        "x",
        "memo",
    )


def test_whole_amount_shares(tmp_path: Path) -> None:
    records = load_transactions(_write(tmp_path) / TRANS_FILE).records
    shares = whole_amount_shares(records, chronological_split(records))
    assert shares["train"]["laundering"] == 1.0  # every 6000.00 is whole
    assert 0.0 < shares["train"]["other"] < 1.0  # x.25 amounts and 15000.00


def test_full_posthoc_run(tmp_path: Path) -> None:
    data_dir = _write(tmp_path)
    digests = {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}
    first = run_posthoc(data_dir, "0" * 64, expected_sha256=digests, sample_size=15)
    assert first["scores_reproduce_registered_run"] is False
    again = run_posthoc(
        data_dir, first["scores_sha256"], expected_sha256=digests, sample_size=15
    )
    assert again["scores_reproduce_registered_run"] is True
    e4c = again["E4c_variants"]
    assert sum(e4c["sender_history"].values()) == e4c["sampled"]
    assert set(e4c["learned"]) == {
        f"{key}@{variant}"
        for key in (
            "P1@explicit_structuring",
            "P2@canonical",
            "P2@explicit_fanout",
            "P3@canonical",
        )
        for variant in VARIANTS
    }
    for tally in e4c["learned"].values():
        assert (
            sum(v for k, v in tally.items() if "_" not in k or k == "not_bound")
            == (e4c["sampled"])
        )
