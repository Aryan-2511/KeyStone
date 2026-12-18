"""Run the second post hoc round-4 diagnostic (ADR-0048; NOT pre-registered).

Retrains as registered, confirms the score digest against the committed round-4
results, then runs E4(c) at the 1% threshold, the amount sweep and the occlusion fixed
in `keystone.assurance.ibm_learned_attribution`. Aggregates only.

    uv run python scripts/run_ibm_learned_attribution.py --data-dir data/external/ibm_aml
"""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path

from keystone.assurance.ibm_learned_attribution import run_attribution

RESULTS = Path("docs/experiments/results")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/external/ibm_aml"))
    parser.add_argument(
        "--out", type=Path, default=RESULTS / "ibm-learned-attribution.json"
    )
    args = parser.parse_args()
    registered = json.loads((RESULTS / "ibm-learned-detector.json").read_text())
    result = run_attribution(args.data_dir, registered["E3_validity"]["scores_sha256"])
    result["environment"] = {
        "platform": platform.platform(),
        "python": platform.python_version(),
    }
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {args.out}")
    print(
        f"  scores reproduce registered run: {result['scores_reproduce_registered_run']}"
    )
    print(f"  thresholds: {result['thresholds']}")
    print(f"  carrier flagged: {result['carrier_flagged']}")
    for key, tally in result["E4c"].items():
        print(f"  E4c {key:26s} {tally}")
    for amount, tally in result["amount_sweep"].items():
        print(f"  sweep {amount:>8s} {tally}")
    for key, tally in result["occlusion"].items():
        print(f"  occlusion {key:16s} {tally}")


if __name__ == "__main__":
    main()
