"""CLI for Phase 4 evaluation harness.

Usage:
  python scripts/run_eval.py
  python scripts/run_eval.py --json data/processed/eval_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import Settings, reset_settings_cache  # noqa: E402
from backend.eval_runner import DEFAULT_THRESHOLDS, print_report, run_eval  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 4 golden/refusal/format/PII/thread eval.")
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=ROOT / "tests" / "fixtures" / "eval",
        help="Directory with golden_faq.json, refusal.json, etc.",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Optional path to write the full JSON report.",
    )
    parser.add_argument(
        "--golden-threshold",
        type=float,
        default=DEFAULT_THRESHOLDS["golden"],
        help="Pass bar for golden FAQ suite (default 0.90).",
    )
    args = parser.parse_args(argv)

    reset_settings_cache()
    settings = Settings(
        vector_store_path=str(ROOT / "data" / "vector_store"),
        processed_data_path=str(ROOT / "data" / "processed"),
        sources_path=str(ROOT / "ingestion" / "sources.yaml"),
    )
    thresholds = {**DEFAULT_THRESHOLDS, "golden": args.golden_threshold}
    report = run_eval(settings=settings, fixtures_dir=args.fixtures, thresholds=thresholds)
    print_report(report)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"  report: {args.json}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
