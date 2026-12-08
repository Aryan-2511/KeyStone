"""Run the pre-registered IBM AML HI-Small experiment and write aggregate results.

Protocol: docs/experiments/ibm-aml-substrate-protocol.md. The code and protocol must
be committed and pushed BEFORE this is run. The input digests are verified against the
protocol's record before any row is read; only aggregates are written.

    uv run python scripts/run_ibm_aml.py --data-dir data/external/ibm_aml \
        --out docs/experiments/results/ibm-aml-substrate-results.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from keystone.assurance.ibm_aml import run_experiment


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/external/ibm_aml"))
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/experiments/results/ibm-aml-substrate-results.json"),
    )
    args = parser.parse_args()
    started = time.monotonic()
    result = run_experiment(args.data_dir)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {args.out} in {time.monotonic() - started:.0f}s")
    rules = result["E1_primary"]["rules"]
    for rule in sorted(rules):
        r = rules[rule]
        print(
            f"  {rule:24s} implicated={r['implicated_transactions']:>8} "
            f"precision={r['precision']} recall={r['recall']} lift={r['lift_over_base_rate']}"
        )
    print(f"  E2a identical: {result['E2a_memo_blindness']['identical']}")
    print(f"  E2d passed:    {result['E2d_false_binding']['passed']}")
    for pair, entry in result["E2bc_seam_binding"].items():
        consequence = {k: v["outcome"] for k, v in entry.get("consequence", {}).items()}
        print(
            f"  {pair}: carrier={entry['carrier_binding']} "
            f"eligible={entry['eligible_carriers']} consequence={consequence}"
        )


if __name__ == "__main__":
    main()
