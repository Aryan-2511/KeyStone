"""Run the post hoc round-4 diagnostic (ADR-0047; NOT pre-registered).

Reads the registered score digest from the committed round-4 results, retrains as
registered, confirms the digest, and runs the two diagnostics fixed in
`keystone.assurance.ibm_learned_posthoc`. Aggregates only.

    uv run python scripts/run_ibm_learned_posthoc.py --data-dir data/external/ibm_aml
"""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path

from keystone.assurance.ibm_learned_posthoc import run_posthoc

RESULTS = Path("docs/experiments/results")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/external/ibm_aml"))
    parser.add_argument(
        "--out", type=Path, default=RESULTS / "ibm-learned-posthoc.json"
    )
    args = parser.parse_args()
    registered = json.loads((RESULTS / "ibm-learned-detector.json").read_text())
    result = run_posthoc(args.data_dir, registered["E3_validity"]["scores_sha256"])
    result["environment"] = {
        "platform": platform.platform(),
        "python": platform.python_version(),
    }
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {args.out}")
    print(
        f"  scores reproduce registered run: {result['scores_reproduce_registered_run']}"
    )
    print(f"  whole-amount share: {result['whole_amount_share']}")
    print(f"  sender history: {result['E4c_variants']['sender_history']}")
    for key, tally in result["E4c_variants"]["learned"].items():
        print(f"  {key:36s} {tally}")


if __name__ == "__main__":
    main()
