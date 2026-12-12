"""Refresh / re-ingest the FAQ corpus (Phase 4).

Fetches allowlisted pages (reusing unchanged raw files by content hash),
rebuilds facts → chunks → vector index, and runs smoke checks.

Usage:
  python scripts/refresh_corpus.py
  python scripts/refresh_corpus.py --from-processed
  python scripts/refresh_corpus.py --skip-fetch
  python scripts/refresh_corpus.py --embedding-backend bge

Optional schedule (examples):
  # Windows Task Scheduler (daily 06:00):
  #   schtasks /Create /TN "ProjectM2Refresh" /SC DAILY /ST 06:00 /TR "c:\\Projects\\Project-M2\\.venv\\Scripts\\python.exe c:\\Projects\\Project-M2\\scripts\\refresh_corpus.py"
  # cron (daily 06:00):
  #   0 6 * * * cd /path/to/Project-M2 && .venv/bin/python scripts/refresh_corpus.py >> data/processed/refresh.log 2>&1
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ingestion.run import main as ingest_main  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh Mutual Fund FAQ corpus (fetch → extract → facts → chunk → index).",
    )
    parser.add_argument(
        "--from-processed",
        action="store_true",
        help="Skip fetch+extract; rebuild facts/chunks/index from extractions.jsonl.",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Reuse existing data/raw; still re-extracts and rebuilds the index.",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip post-index smoke checks.",
    )
    parser.add_argument(
        "--embedding-backend",
        choices=("openai", "bge", "local"),
        default="bge",
        help="Embedding backend for the rebuilt index (default: bge).",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    ingest_argv: list[str] = ["--embedding-backend", args.embedding_backend]
    if args.from_processed:
        ingest_argv.append("--from-processed")
    elif args.skip_fetch:
        ingest_argv.append("--skip-fetch")
    if args.skip_smoke:
        ingest_argv.append("--skip-smoke")
    if args.verbose:
        ingest_argv.append("--verbose")

    print("Refreshing corpus (upsert by doc_id / content hash; index rebuilt from chunks)…")
    return ingest_main(ingest_argv)


if __name__ == "__main__":
    raise SystemExit(main())
