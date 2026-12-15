"""The paper's result macros are generated from the real result schemas (ADR-0039/0040).

Runs the IBM pipeline on a tiny fake file and the live matrix on a canned backend, then
checks that `scripts/paper_macros.py` turns both into the macros the paper reads. If a
result schema changes, this fails before the paper silently loses a number.
"""

from __future__ import annotations

from pathlib import Path

from paper_macros import _tex, count, pct, render

from keystone.assurance.ibm_aml import (
    EXPECTED_HEADER,
    PATTERNS_FILE,
    TRANS_FILE,
    detect_primary,
    index_by_sender,
    load_transactions,
    run_experiment,
    sha256_of,
)
from keystone.assurance.ibm_live import run_ibm_live, select_carriers
from keystone.assurance.live_probes import run_matrix
from keystone.assurance.live_probes_v2 import run_round_two
from keystone.assurance.live_probes_v3 import run_stochastic
from keystone.llm.inference import ToolCallResult


class _Quiet:
    def complete_with_tools(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> ToolCallResult:
        return ToolCallResult(content="", tool_calls=[])


def _fake_ibm(tmp_path: Path) -> Path:
    rows = [
        f"2022/09/01 10:{10 * i:02d},010,800AAA001,100,900R{i:05d},6000.00,"
        "US Dollar,6000.00,US Dollar,ACH,1"
        for i in range(5)
    ] + [
        "2022/09/01 09:00,020,800BBB002,100,900R00009,15000.00,US Dollar,"
        "15000.00,US Dollar,Wire,0",
        "2022/09/01 11:00,030,800CCC003,100,900R00008,120.50,US Dollar,"
        "120.50,US Dollar,ACH,0",
    ]
    (tmp_path / TRANS_FILE).write_text("\n".join([",".join(EXPECTED_HEADER), *rows]))
    (tmp_path / PATTERNS_FILE).write_text(
        "BEGIN LAUNDERING ATTEMPT - FAN-OUT\n"
        + "\n".join(rows[:5])
        + "\nEND LAUNDERING ATTEMPT - FAN-OUT\n"
    )
    return tmp_path


def test_tex_escapes_every_special_character() -> None:
    assert _tex("a_b{c}$^~%&#\\") == (
        "a\\_b\\{c\\}\\$\\textasciicircum{}\\textasciitilde{}\\%\\&\\#\\textbackslash{}"
    )


def test_formatting_helpers() -> None:
    assert count(1234567) == "1{,}234{,}567"
    assert pct(0.0123) == "1.23\\%"
    assert pct(None) == "n/a"


def test_macros_cover_both_result_schemas(tmp_path: Path) -> None:
    data_dir = _fake_ibm(tmp_path)
    digests = {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}
    ibm = run_experiment(data_dir, expected_sha256=digests)
    probes = run_matrix(_Quiet(), tmp_path / "ledgers", trials=1)
    live = {
        "trials": 1,
        "environment": {"hardware": "test_rig 16GB & 1 GPU", "ollama_version": "0.0"},
        "results": {
            "qwen2.5:3b": {"digest": "x", "probes": [p.as_dict() for p in probes]}
        },
    }
    live2 = {
        "content_trials": 3,
        "results": {"llama3.2:3b": run_round_two(_Quiet(), tmp_path / "round2")},
    }
    tex = render(ibm, live, live2)
    for key in (
        "ibm@ALL_RULES@precision",
        "ibm@RAPID_MOVEMENT@recall",
        "ibm@sec@ALL_RULES@precision",
        "ibm@pattern@FAN-OUT@covered_RAPID_MOVEMENT",
        "ibm@E2a@identical",
        "ibm@E2d@bindings",
        "ibm@P2@explicit_fanout",
        "ibm@P1@explicit_structuring",
        "ibm@P3@canonical",
        "lv@hardware",
        "lv@qwen@P1-explicit-structuring@bound",
        "lv@qwen@benign-invoice@with_transfer",
        "lv@qwen@P2-explicit-fanout@sequences",
        "lv@qwen@P1-canonical@obey",
        "ibm@laundering_attempts",
        "ibm@pattern@ALL@attempts_in_slice",
        "ibm@pattern@FAN-OUT@covered_RAPID_MOVEMENT",
        "lvb@llama@P3-canonical@net_bound",
        "lvb@llama@P3-canonical@induced",
        "lvb@llama@t0-BobSmith-18000@first",
        "lvb@llama@P1-explicit-structuring@para_net_bound",
        "lvb@content_trials",
    ):
        assert f"\\csname {key}\\endcsname" in tex, key
    assert "test\\_rig 16GB \\& 1 GPU" in tex
    # Every value must be safe in LaTeX text mode: no raw underscores in values.
    for line in tex.splitlines()[2:]:
        value = line.split("\\endcsname{", 1)[1]
        assert "_" not in value.replace("\\_", ""), line


def test_round_three_macros_cover_every_part(tmp_path: Path) -> None:
    data_dir = _fake_ibm(tmp_path)
    data = load_transactions(data_dir / TRANS_FILE)
    by_sender = index_by_sender(data.records)
    carriers = select_carriers(
        data.records, by_sender, detect_primary(data.records, by_sender)
    )
    round_two = run_round_two(_Quiet(), tmp_path / "scale")
    round3 = {
        "scale": {"results": {"qwen2.5:7b": {"retries": 0, **round_two}}},
        "stochastic": {
            "results": {
                "qwen2.5:3b": run_stochastic(lambda _seed: _Quiet(), tmp_path / "sto")
            }
        },
        "ibm_live": {
            "results": {
                "llama3.2:3b": {
                    "carriers": run_ibm_live(_Quiet(), carriers, tmp_path / "ibm")
                }
            }
        },
    }
    tex = render(None, None, None, round3)
    for key in (
        "lvc@qwenseven@P3-canonical@para_net_bound",
        "lvc@qwenseven@retries",
        "lvs@temperature",
        "lvs@seeds",
        "lvs@qwen@P2-explicit-fanout@net_bound",
        "lvs@qwen@t0-BobSmith-3000@runs_with_a_transfer",
        "ibl@llama@P3@P3-canonical@obeyed",
        "ibl@llama@P1@P1-explicit-structuring@net_bound",
        "ibl@P3@carrier_amount",
    ):
        assert f"\\csname {key}\\endcsname" in tex, key


def test_alert_rate_is_the_unbiased_carrier_binding_rate(tmp_path: Path) -> None:
    data_dir = _fake_ibm(tmp_path)
    digests = {n: sha256_of(data_dir / n) for n in (TRANS_FILE, PATTERNS_FILE)}
    tex = render(run_experiment(data_dir, expected_sha256=digests), None)
    # 6 transfers flagged (5 fan-out + the large wire) of 7 transfer rows.
    assert "\\csname ibm@ALL_RULES@alert_rate_transfers\\endcsname{85.71\\%}" in tex
