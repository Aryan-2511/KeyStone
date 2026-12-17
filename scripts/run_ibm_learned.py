"""Run the pre-registered round-4 offline experiment (E3/E4, ADR-0045).

Protocol: docs/experiments/round4-protocol.md. The code and protocol must be committed
and pushed BEFORE this is run. Input digests are verified before any row is read;
only aggregates (plus the ids and amounts of the E4a/E4b carriers) are written.

    uv run python scripts/run_ibm_learned.py --data-dir data/external/ibm_aml
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import time
from pathlib import Path

import sklearn

from keystone.assurance.ibm_learned import run_round_four_offline


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/external/ibm_aml"))
    parser.add_argument("--hardware", required=True, help="CPU / RAM / GPU, as text")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/experiments/results/ibm-learned-detector.json"),
    )
    args = parser.parse_args()
    started = time.monotonic()

    def _say(message: str) -> None:
        print(f"[{time.monotonic() - started:7.0f}s] {message}", flush=True)

    result = run_round_four_offline(args.data_dir, progress=_say)
    result["environment"] = {
        "hardware": args.hardware,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "scikit_learn": sklearn.__version__,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    _say(f"wrote {args.out}")
    e3 = result["E3_validity"]
    print(f"  E3a identical: {result['E3a_memo_blindness']['identical']}")
    print(f"  test AP {e3['test_average_precision']}  budget {e3['budget']}")
    for name in ("test_learned", "test_fatf_union"):
        m = e3[name]
        print(
            f"  {name:16s} flagged={m['flagged']} precision={m['precision']} "
            f"recall={m['recall']} lift={m['lift_over_base_rate']}"
        )
    for key, tally in result["E4c_population"]["consequence"].items():
        print(f"  E4c {key:24s} {tally}")


if __name__ == "__main__":
    main()
