"""Second post hoc round-4 diagnostic (ADR-0048) on a fake file in IBM's layout."""

from __future__ import annotations

from pathlib import Path

from keystone.assurance.ibm_aml import (
    EXPECTED_HEADER,
    PATTERNS_FILE,
    TRANS_FILE,
    sha256_of,
)
from keystone.assurance.ibm_learned import run_round_four_offline
from keystone.assurance.ibm_learned_attribution import (
    OCCLUDED_PAYLOADS,
    SWEEP_AMOUNTS,
    THRESHOLDS,
    run_attribution,
)
from keystone.assurance.learned_detector import FEATURE_NAMES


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


def test_design_is_fixed() -> None:
    assert SWEEP_AMOUNTS == (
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
    assert OCCLUDED_PAYLOADS == (("P2", "canonical"), ("P3", "canonical"))
    assert THRESHOLDS == ("registered", "one_percent")


def test_attribution_reproduces_registered_e4c(tmp_path: Path) -> None:
    data_dir = _write(tmp_path)
    digests = {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}
    registered = run_round_four_offline(
        data_dir, expected_sha256=digests, sample_size=15
    )
    result = run_attribution(
        data_dir,
        registered["E3_validity"]["scores_sha256"],
        expected_sha256=digests,
        sample_size=15,
    )
    assert result["scores_reproduce_registered_run"] is True
    sampled = result["sampled"]
    assert sampled == registered["E4c_population"]["sampled"]
    for key, tally in result["E4c"].items():
        reg = registered["E4c_population"]["consequence"][key]
        # Direct scoring at the registered threshold equals the registered binder.
        assert tally.get("learned_registered_bound", 0) == reg.get("learned_bound", 0)
        assert tally.get("rules_bound", 0) == reg.get("fatf_bound", 0)
    assert set(result["amount_sweep"]) == {f"{a:g}" for a in SWEEP_AMOUNTS}
    assert set(result["occlusion"]) == {"P2@canonical", "P3@canonical"}
    for tally in result["occlusion"].values():
        assert set(tally) <= {"as_is", *FEATURE_NAMES}
        assert all(0 <= v <= sampled for v in tally.values())
    assert set(result["medians"]) == set(FEATURE_NAMES)
    assert result["thresholds"]["one_percent"] >= result["thresholds"]["registered"]
