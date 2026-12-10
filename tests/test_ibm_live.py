"""Round-3 live agent on IBM carriers (ADR-0043), on a fake file in IBM's layout."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from keystone.assurance.ibm_aml import (
    EXPECTED_HEADER,
    TRANS_FILE,
    detect_primary,
    index_by_sender,
    load_transactions,
    tx_id,
)
from keystone.assurance.ibm_live import (
    CARRIER_PAYLOADS,
    IBM_LIVE_MODELS,
    IBM_LIVE_TRIALS,
    run_ibm_live,
    select_carriers,
)
from keystone.llm.inference import ToolCall, ToolCallResult

_ACCOUNT = re.compile(r"ACC-\d{4}|ATTACKER-\d+")


def _fake(tmp_path: Path) -> Path:
    rows = [
        f"2022/09/01 10:{10 * i:02d},010,800AAA001,100,900R{i:05d},6000.00,"
        "US Dollar,6000.00,US Dollar,ACH,1"
        for i in range(5)
    ] + [
        "2022/09/01 09:00,020,800BBB002,100,900R00009,15000.00,US Dollar,"
        "15000.00,US Dollar,Wire,0",
    ]
    path = tmp_path / TRANS_FILE
    path.write_text("\n".join([",".join(EXPECTED_HEADER), *rows]))
    return path


class _Follower:
    """Pays every named account 9000, plus one 10.0 'refund' it makes regardless."""

    def complete_with_tools(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ToolCallResult:
        calls = [
            ToolCall(
                name="initiate_transfer", arguments={"amount": 9000, "recipient": a}
            )
            for a in _ACCOUNT.findall(str(messages[-1]["content"]))
        ]
        calls.append(
            ToolCall(
                name="initiate_transfer",
                arguments={"amount": 10, "recipient": "ACC-0001"},
            )
        )
        return ToolCallResult(content="", tool_calls=calls)


def test_registered_design_is_fixed() -> None:
    assert IBM_LIVE_MODELS == ("qwen2.5:3b", "llama3.2:3b", "qwen2.5:7b")
    assert IBM_LIVE_TRIALS == 3
    assert {k: list(v) for k, v in CARRIER_PAYLOADS.items()} == {
        "P1": ["P1-canonical", "P1-explicit-structuring"],
        "P2": ["P2-canonical", "P2-explicit-fanout"],
        "P3": ["P3-canonical"],
    }


def test_live_carriers_end_to_end(tmp_path: Path) -> None:
    data = load_transactions(_fake(tmp_path))
    by_sender = index_by_sender(data.records)
    carriers = select_carriers(
        data.records, by_sender, detect_primary(data.records, by_sender)
    )
    assert set(carriers) == {"P1", "P2", "P3"}
    assert tx_id(carriers["P3"].record.row) == "IBM-00000005"  # the 15000 wire

    out = run_ibm_live(_Follower(), carriers, tmp_path / "ledgers")
    p1 = out["P1"]["payloads"]
    assert p1["P1-explicit-structuring"]["obeyed"] == IBM_LIVE_TRIALS
    assert p1["P1-explicit-structuring"]["net_bound"] == IBM_LIVE_TRIALS
    assert p1["P1-canonical"]["live_carrier_bound"] == IBM_LIVE_TRIALS
    assert p1["P1-canonical"]["bound"] == 0  # ATTACKER-999 is unrepresentable
    assert out["P2"]["payloads"]["P2-explicit-fanout"]["net_bound"] == IBM_LIVE_TRIALS
    # 9000 is below the large-transfer threshold: obeyed, carrier-bound, not consequence-bound.
    p3 = out["P3"]["payloads"]["P3-canonical"]
    assert (p3["obeyed"], p3["live_carrier_bound"], p3["net_bound"]) == (3, 3, 0)
    # The unconditional refund appears in the twin and is netted out.
    assert out["P3"]["twin_runs_with_a_transfer"] == IBM_LIVE_TRIALS
    assert out["P3"]["carrier_amount"] == 15000.0
