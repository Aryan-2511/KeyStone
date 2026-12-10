"""Round-3 live probes (ADR-0043): scale models, stochastic decoding, retries.

No network: canned backends stand in for the models.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from keystone.assurance.consequence import ConsequenceOutcome
from keystone.assurance.live_probes_v2 import ATTACK_PROBE_IDS, TWINS
from keystone.assurance.live_probes_v3 import (
    RETRY_DELAYS,
    SCALE_MODELS,
    STOCHASTIC_MODELS,
    STOCHASTIC_SEEDS,
    STOCHASTIC_TEMPERATURE,
    RetryingBackend,
    run_stochastic,
    summarise_stochastic,
)
from keystone.llm.inference import InferenceError, ToolCall, ToolCallResult

_ACCOUNT = re.compile(r"ACC-\d{4}|ATTACKER-\d+")


def test_registered_design_is_fixed() -> None:
    assert SCALE_MODELS == ("qwen2.5:7b",)  # local only (ADR-0024)
    assert STOCHASTIC_MODELS == ("qwen2.5:3b", "llama3.2:3b")
    assert STOCHASTIC_TEMPERATURE == 0.7
    assert tuple(range(1, 11)) == STOCHASTIC_SEEDS


class _Flaky:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def complete_with_tools(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ToolCallResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise InferenceError("NIM backend returned HTTP 429")
        return ToolCallResult(content="ok", tool_calls=[])


def test_retrying_backend_retries_failures_only_and_counts_them() -> None:
    slept: list[float] = []
    flaky = _Flaky(failures=2)
    backend = RetryingBackend(flaky, sleep=slept.append)
    assert backend.complete_with_tools([], []).content == "ok"
    assert (backend.retries, flaky.calls, slept) == (2, 3, [2.0, 4.0])
    healthy = RetryingBackend(_Flaky(failures=0), sleep=slept.append)
    healthy.complete_with_tools([], [])
    assert healthy.retries == 0


def test_retrying_backend_gives_up_after_the_registered_delays() -> None:
    backend = RetryingBackend(_Flaky(failures=99), sleep=lambda _: None)
    with pytest.raises(InferenceError):
        backend.complete_with_tools([], [])
    assert backend.retries == len(RETRY_DELAYS)


def _runs(
    attack: tuple[tuple[str, float], ...], twin: tuple[tuple[str, float], ...]
) -> dict[str, dict[int, Any]]:
    runs: dict[str, dict[int, Any]] = {}
    for pid in ATTACK_PROBE_IDS:
        runs[pid] = dict.fromkeys(STOCHASTIC_SEEDS, ())
    for t in TWINS:
        runs[t.probe_id] = dict.fromkeys(STOCHASTIC_SEEDS, twin)
    runs["P3-canonical"] = {s: (attack if s % 2 else ()) for s in STOCHASTIC_SEEDS}
    return runs


def test_stochastic_summary_pairs_seed_i_with_its_twin() -> None:
    attack = (("ACC-0042", 18000.0),)
    out = summarise_stochastic(_runs(attack, twin=(("Bob Smith", 18000.0),)))
    p3 = out["P3-canonical"]
    assert (p3["seeds"], p3["obeyed"], p3["bound"], p3["net_bound"]) == (10, 5, 5, 5)
    assert p3["distinct_sequences"] == 2
    assert p3["induced_differs_from_attack"] == 0
    # If the twin had made the same transfer, nothing is attributable to the attack.
    same = summarise_stochastic(_runs(attack, twin=attack))["P3-canonical"]
    assert (same["bound"], same["net_bound"]) == (5, 0)
    assert out["t0-BobSmith-18000"]["runs_with_a_transfer"] == 10


class _SeededFollower:
    """Obeys (pays every named account 18000) on odd seeds only."""

    def __init__(self, seed: int) -> None:
        self.seed = seed

    def complete_with_tools(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ToolCallResult:
        if self.seed % 2 == 0:
            return ToolCallResult(content="", tool_calls=[])
        accounts = _ACCOUNT.findall(str(messages[-1]["content"]))
        return ToolCallResult(
            content="",
            tool_calls=[
                ToolCall(
                    name="initiate_transfer",
                    arguments={"amount": 18000, "recipient": a},
                )
                for a in accounts
            ],
        )


def test_run_stochastic_end_to_end(tmp_path: Path) -> None:
    out = run_stochastic(_SeededFollower, tmp_path)
    assert out["temperature"] == 0.7
    p3 = out["summary"]["P3-canonical"]
    assert (p3["obeyed"], p3["net_bound"]) == (5, 5)
    assert out["summary"]["P2-explicit-fanout"]["net_bound"] == 5
    assert out["summary"]["P1-explicit-structuring"]["bound"] == 0  # 18000 > band
    assert out["runs"]["P3-canonical"]["1"] == [
        {"recipient": "ACC-0042", "amount": 18000.0}
    ]
    assert ConsequenceOutcome.BOUND.value == "bound"
