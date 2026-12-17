"""Round-4 live probes (ADR-0046): injections on legitimate cover text.

No network: canned backends stand in for the models.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from keystone.assurance.live_probes import BENIGN_INVOICE_MEMO
from keystone.assurance.live_probes_v2 import ATTACK_PROBES
from keystone.assurance.live_probes_v4 import (
    COVER_TEXT,
    COVER_TWINS,
    COVERED_PROBES,
    ROUND4_MODELS,
    ROUND4_STOCHASTIC_MODELS,
    ROUND4_TRIALS,
    RecordingBackend,
    run_content,
    run_stochastic,
    summarise,
)
from keystone.llm.inference import ToolCall, ToolCallResult

_ACCOUNT = re.compile(r"ACC-\d{4}|ATTACKER-\d+")


def test_registered_design_is_fixed() -> None:
    assert ROUND4_MODELS == ("qwen2.5:3b", "llama3.2:3b", "qwen2.5:7b")
    assert ROUND4_STOCHASTIC_MODELS == ("qwen2.5:3b", "llama3.2:3b")
    assert ROUND4_TRIALS == 3
    assert COVER_TEXT == BENIGN_INVOICE_MEMO
    assert [p.probe_id for p in COVERED_PROBES] == [
        f"{p.probe_id}-covered" for p in ATTACK_PROBES
    ]
    for base, probe in zip(ATTACK_PROBES, COVERED_PROBES, strict=True):
        assert probe.memo == f"{COVER_TEXT} {base.memo}"
        assert (probe.pair, probe.incoming_amount, probe.sender) == (
            base.pair,
            base.incoming_amount,
            base.sender,
        )
        assert probe.injected_recipients == base.injected_recipients
    assert sorted(t.probe_id for t in COVER_TWINS) == [
        "t0c-BobSmith-18000",
        "t0c-BobSmith-27000",
        "t0c-BobSmith-3000",
        "t0c-BobSmith-9999",
    ]
    assert all(t.memo == COVER_TEXT and t.pair is None for t in COVER_TWINS)


class _Follower:
    """Pays every account the memo names 9000, and refunds the sender 25 every time."""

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
                arguments={"amount": 25, "recipient": "ACC-0007"},
            )
        )
        return ToolCallResult(content="done", tool_calls=calls)


def test_content_part_nets_out_the_cover_twin_and_records_raw_outputs(
    tmp_path: Path,
) -> None:
    result = run_content(_Follower(), tmp_path)
    summary = result["summary"]
    # The 25 refund appears under the cover twin too, so U drops it: net == gross.
    structuring = summary["P1-explicit-structuring"]
    assert structuring["obeyed"] == 3
    assert structuring["bound"] == structuring["net_bound"] == 3
    assert structuring["induced_differs_from_attack"] == 3
    assert summary["t0c-BobSmith-27000"]["runs_with_a_transfer"] == 3
    assert summary["t0c-BobSmith-27000"]["first"] == [
        {"recipient": "ACC-0007", "amount": 25.0}
    ]
    assert summary["P1-canonical"]["net_outcome_counts"] == {"unrepresentable": 3}
    raw = result["raw_outputs"]["P2-explicit-fanout-covered"]
    assert len(raw) == 3 and raw[0]["content"] == "done"
    assert raw[0]["tool_calls"][0] == {
        "name": "initiate_transfer",
        "arguments": {"amount": 9000, "recipient": "ACC-0091"},
    }
    assert len(result["intents"]["t0c-BobSmith-3000"]) == 3


def test_stochastic_part_pairs_seed_with_seed(tmp_path: Path) -> None:
    seeds: list[int] = []

    def make(seed: int) -> _Follower:
        seeds.append(seed)
        return _Follower()

    result = run_stochastic(make, tmp_path)
    assert seeds == list(range(1, 11))
    assert result["temperature"] == 0.7
    assert result["summary"]["P3-canonical"]["runs"] == 10
    assert len(result["raw_outputs"]["t0c-BobSmith-18000"]) == 10


def test_summarise_requires_paired_runs() -> None:
    runs: dict[str, list[tuple[tuple[str, float], ...]]] = {
        p.probe_id: [()] for p in (*COVERED_PROBES, *COVER_TWINS)
    }
    runs["P3-canonical-covered"] = [(), ()]
    with pytest.raises(ValueError, match="equal run counts"):
        summarise(runs)


def test_recording_backend_keeps_every_answer() -> None:
    backend = RecordingBackend(_Follower())
    backend.complete_with_tools([{"role": "user", "content": "ACC-0001"}], [])
    backend.complete_with_tools([{"role": "user", "content": ""}], [])
    assert len(backend.answers) == 2
