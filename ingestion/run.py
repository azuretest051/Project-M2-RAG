"""Phase 1 Task 6 — single ingest CLI.

Pipeline: fetch → extract → facts → chunk → index → smoke

Usage:
  python -m ingestion.run
  python -m ingestion.run --skip-fetch
  python -m ingestion.run --from-processed
  python -m ingestion.run --smoke-only
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from ingestion.chunk import build_chunks
from ingestion.embed_index import build_index
from ingestion.extract import extract_all
from ingestion.facts import build_facts
from ingestion.fetch import fetch_all
from ingestion.smoke import run_smoke_checks

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
INGEST_LOG_NAME = "ingest_log.json"


@dataclass
class IngestSummary:
    """Counts and paths from a full (or partial) ingest run."""

    started_at: str
    finished_at: str | None = None
    mode: str = "full"
    pages_fetched_ok: int | None = None
    pages_fetched_failed: int | None = None
    pages_planned: int | None = None
    documents_extracted: int | None = None
    field_hit_counts: dict[str, int] = field(default_factory=dict)
    schemes_in_facts: int | None = None
    process_facts: int | None = None
    missing_field_notes: list[str] = field(default_factory=list)
    chunks_indexed: int | None = None
    embedding_backend: str | None = None
    embedding_model: str | None = None
    smoke_ok: bool | None = None
    smoke_failures: list[str] = field(default_factory=list)
    paths: dict[str, str | None] = field(default_factory=dict)
    ok: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load_env() -> None:
    env_path = ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    else:
        load_dotenv(ROOT / ".env.example")


def _resolve_under_root(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return p


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def _write_ingest_log(processed_dir: Path, summary: IngestSummary) -> str:
    processed_dir.mkdir(parents=True, exist_ok=True)
    path = processed_dir / INGEST_LOG_NAME
    path.write_text(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return _display_path(path)


def run_ingest(
    *,
    skip_fetch: bool = False,
    from_processed: bool = False,
    smoke_only: bool = False,
    skip_smoke: bool = False,
    embedding_backend: str | None = None,
) -> IngestSummary:
    """Run the Phase 1 ingest pipeline and return a summary with counts."""
    _load_env()
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_dir = _resolve_under_root(os.getenv("RAW_DATA_PATH", "data/raw"))
    processed_dir = _resolve_under_root(os.getenv("PROCESSED_DATA_PATH", "data/processed"))
    vector_dir = _resolve_under_root(os.getenv("VECTOR_STORE_PATH", "data/vector_store"))

    if smoke_only:
        mode = "smoke_only"
    elif from_processed:
        mode = "from_processed"
    elif skip_fetch:
        mode = "skip_fetch"
    else:
        mode = "full"

    summary = IngestSummary(started_at=started, mode=mode)
    summary.paths = {
        "raw_dir": _display_path(raw_dir),
        "processed_dir": _display_path(processed_dir),
        "vector_dir": _display_path(vector_dir),
    }

    try:
        if smoke_only:
            smoke = run_smoke_checks(vector_dir=vector_dir)
            summary.smoke_ok = smoke.ok
            summary.smoke_failures = list(smoke.failures)
            summary.chunks_indexed = smoke.chunk_count
            summary.ok = smoke.ok
            summary.finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            log_path = _write_ingest_log(processed_dir, summary)
            summary.paths["ingest_log"] = log_path
            return summary

        if not from_processed:
            if not skip_fetch:
                logger.info("Step 1/5: fetch")
                fetch_result = fetch_all(raw_dir=raw_dir)
                summary.pages_fetched_ok = fetch_result.ok_count
                summary.pages_fetched_failed = fetch_result.fail_count
                summary.pages_planned = fetch_result.targets_planned
                if fetch_result.fail_count:
                    logger.warning(
                        "Fetch had %d failure(s); continuing with successful pages",
                        fetch_result.fail_count,
                    )
                if fetch_result.ok_count == 0:
                    summary.ok = False
                    summary.finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    summary.paths["ingest_log"] = _write_ingest_log(processed_dir, summary)
                    return summary
            else:
                logger.info("Step 1/5: fetch skipped (using existing raw/manifest)")

            logger.info("Step 2/5: extract")
            extract_result = extract_all(raw_dir=raw_dir, processed_dir=processed_dir)
            summary.documents_extracted = extract_result.document_count
            summary.field_hit_counts = extract_result.field_hit_counts()
            summary.paths["extractions"] = extract_result.extractions_path
            if extract_result.document_count == 0:
                summary.ok = False
                summary.finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                summary.paths["ingest_log"] = _write_ingest_log(processed_dir, summary)
                return summary
        else:
            logger.info("Steps 1–2 skipped (--from-processed)")

        logger.info("Step 3/5: facts")
        facts_result = build_facts(processed_dir=processed_dir)
        summary.schemes_in_facts = facts_result.scheme_count
        summary.process_facts = facts_result.process_fact_count
        summary.missing_field_notes = list(facts_result.missing_field_notes)
        summary.paths["facts"] = facts_result.facts_path

        logger.info("Step 4/5: chunk")
        chunk_result = build_chunks(processed_dir=processed_dir)
        summary.paths["chunks"] = chunk_result.chunks_path

        logger.info("Step 5/5: embed & index")
        index_result = build_index(
            processed_dir=processed_dir,
            vector_dir=vector_dir,
            backend=embedding_backend,
            run_smoke=False,
        )
        summary.chunks_indexed = index_result.chunk_count
        summary.embedding_backend = index_result.embedding_backend
        summary.embedding_model = index_result.embedding_model
        summary.paths["vector_dir"] = index_result.vector_dir

        if not skip_smoke:
            logger.info("Smoke checks")
            smoke = run_smoke_checks(vector_dir=vector_dir)
            summary.smoke_ok = smoke.ok
            summary.smoke_failures = list(smoke.failures)
            summary.ok = smoke.ok and (summary.chunks_indexed or 0) > 0
        else:
            summary.smoke_ok = None
            summary.ok = (summary.chunks_indexed or 0) > 0

    except Exception as exc:
        logger.exception("Ingest failed: %s", exc)
        summary.ok = False
        summary.smoke_failures.append(f"{type(exc).__name__}: {exc}")

    summary.finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary.paths["ingest_log"] = _write_ingest_log(processed_dir, summary)
    return summary


def _print_summary(summary: IngestSummary) -> None:
    status = "OK" if summary.ok else "FAIL"
    print(f"Ingest {status} (mode={summary.mode})")
    if summary.pages_planned is not None:
        print(
            f"  pages fetched: {summary.pages_fetched_ok}/{summary.pages_planned} "
            f"(failed={summary.pages_fetched_failed})"
        )
    if summary.documents_extracted is not None:
        print(f"  documents extracted: {summary.documents_extracted}")
        if summary.field_hit_counts:
            hits = ", ".join(f"{k}={v}" for k, v in summary.field_hit_counts.items())
            print(f"  field hits: {hits}")
    if summary.schemes_in_facts is not None:
        print(
            f"  facts: {summary.schemes_in_facts} schemes, "
            f"{summary.process_facts} process facts"
        )
    for note in summary.missing_field_notes:
        print(f"  missing: {note}")
    if summary.chunks_indexed is not None:
        print(
            f"  chunks indexed: {summary.chunks_indexed} "
            f"({summary.embedding_backend}/{summary.embedding_model})"
        )
    if summary.smoke_ok is not None:
        print(f"  smoke: {'PASS' if summary.smoke_ok else 'FAIL'}")
        for failure in summary.smoke_failures:
            print(f"    - {failure}")
    log_path = (summary.paths or {}).get("ingest_log")
    if log_path:
        print(f"  log: {log_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Mutual Fund FAQ corpus ingest (fetch → extract → facts → chunk → index).",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Reuse existing data/raw (and manifest); still re-extracts.",
    )
    parser.add_argument(
        "--from-processed",
        action="store_true",
        help="Skip fetch+extract; rebuild facts → chunks → index from extractions.jsonl.",
    )
    parser.add_argument(
        "--smoke-only",
        action="store_true",
        help="Only run retrieval smoke checks against the existing vector store.",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip post-index smoke checks.",
    )
    parser.add_argument(
        "--embedding-backend",
        choices=("openai", "bge", "local"),
        default=None,
        help="Override EMBEDDING_BACKEND for this run (openai | bge | local).",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Alias for a full re-fetch + rebuild (Phase 4 refresh job).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Debug logging.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.refresh and (args.skip_fetch or args.from_processed or args.smoke_only):
        parser.error("--refresh is a full re-fetch; do not combine with skip/from-processed/smoke-only")
    if args.smoke_only and (args.skip_fetch or args.from_processed):
        parser.error("--smoke-only cannot be combined with --skip-fetch/--from-processed")
    if args.from_processed and args.skip_fetch:
        parser.error("Use either --from-processed or --skip-fetch, not both")

    summary = run_ingest(
        skip_fetch=args.skip_fetch,
        from_processed=args.from_processed,
        smoke_only=args.smoke_only,
        skip_smoke=args.skip_smoke,
        embedding_backend=args.embedding_backend,
    )
    _print_summary(summary)
    return 0 if summary.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
