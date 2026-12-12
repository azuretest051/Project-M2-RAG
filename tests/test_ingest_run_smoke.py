"""Phase 1 Tasks 6–7 — ingest CLI orchestration and smoke checks."""

from __future__ import annotations

import json
from pathlib import Path

from ingestion.chunk import build_chunks
from ingestion.embed_index import build_index
from ingestion.facts import build_facts
from ingestion.run import run_ingest
from ingestion.smoke import run_smoke_checks

ROOT = Path(__file__).resolve().parents[1]


def _write_min_extractions(processed: Path) -> None:
    rows = [
        {
            "role": "official_scheme_page",
            "scheme_id": "hdfc-mid-cap-fund-direct-growth",
            "scheme_name": "HDFC Mid Cap Fund - Direct Growth",
            "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.73%",
                "exit_load": "Exit Load of 1.00% if redeemed within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY Midcap 150 Index (Total Returns Index)",
                "statements_process": None,
            },
        },
        {
            "role": "official_scheme_page",
            "scheme_id": "hdfc-small-cap-fund-direct-growth",
            "scheme_name": "HDFC Small Cap Fund - Direct Growth",
            "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-small-cap-fund/regular",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.79%",
                "exit_load": "Exit Load of 1.00% within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "BSE 250 SmallCap Index (Total Returns Index)",
                "statements_process": None,
            },
        },
        {
            "role": "official_scheme_page",
            "scheme_id": "hdfc-large-cap-fund-direct-growth",
            "scheme_name": "HDFC Large Cap Fund - Direct Growth",
            "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-large-cap-fund/regular",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.99%",
                "exit_load": "Exit Load of 1.00% within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY 100 (Total Return Index)",
                "statements_process": None,
            },
        },
        {
            "role": "official_scheme_page",
            "scheme_id": "hdfc-silver-etf-fof-direct-growth",
            "scheme_name": "HDFC Silver ETF FoF - Direct Growth",
            "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-silver-etf-fund-fund/direct",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.22%",
                "exit_load": "Exit Load of 1% within 15 days.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "Domestic Prices of physical Silver",
                "statements_process": None,
            },
        },
        {
            "role": "official_scheme_page",
            "scheme_id": "hdfc-multi-cap-fund-direct-growth",
            "scheme_name": "HDFC Multi Cap Fund - Direct Growth",
            "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-multi-cap-fund/regular",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.95%",
                "exit_load": "Exit Load of 1.00% within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY500 MultiCap 50:25:25 (TRI)",
                "statements_process": None,
            },
        },
        {
            "role": "factsheets_index",
            "scheme_id": None,
            "source_url": "https://www.hdfcfund.com/mutual-funds/factsheets",
            "fetched_at": "2026-11-29",
            "fields": {},
        },
        {
            "role": "process_doc",
            "doc_id": "download-statements-capital-gains",
            "source_url": "https://www.amfiindia.com",
            "fetched_at": "2026-11-29",
            "fields": {
                "statements_process": (
                    "CAMS and KFintech provide consolidated account statement (CAS) "
                    "via e-CAS. MF Central also lets investors download Portfolio & CAS."
                )
            },
        },
    ]
    processed.mkdir(parents=True, exist_ok=True)
    with (processed / "extractions.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def test_smoke_checks_pass_on_full_local_index(tmp_path: Path, monkeypatch):
    processed = tmp_path / "processed"
    vector_dir = tmp_path / "vector_store"
    _write_min_extractions(processed)

    monkeypatch.setenv("PROCESSED_DATA_PATH", str(processed))
    monkeypatch.setenv("VECTOR_STORE_PATH", str(vector_dir))
    monkeypatch.chdir(tmp_path)

    # Build under tmp paths via explicit args (not env-relative to ROOT)
    build_facts(processed_dir=processed, write_output=True)
    build_chunks(processed_dir=processed, write_output=True)
    build_index(
        processed_dir=processed,
        vector_dir=vector_dir,
        backend="local",
        run_smoke=False,
    )

    smoke = run_smoke_checks(vector_dir=vector_dir, sources_path=ROOT / "ingestion" / "sources.yaml")
    assert smoke.ok, smoke.failures
    assert len(smoke.scheme_ids_found) == 5
    assert smoke.provenance_ok
    expense = smoke.query_results[0]
    assert expense["ok"]
    assert expense["top_field_type"] == "expense_ratio"
    assert expense["top_scheme_id"] == "hdfc-mid-cap-fund-direct-growth"
    assert "hdfcfund.com" in expense["top_source_url"]


def test_run_ingest_from_processed(tmp_path: Path, monkeypatch):
    processed = tmp_path / "processed"
    vector_dir = tmp_path / "vector_store"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    _write_min_extractions(processed)

    monkeypatch.setenv("RAW_DATA_PATH", str(raw_dir))
    monkeypatch.setenv("PROCESSED_DATA_PATH", str(processed))
    monkeypatch.setenv("VECTOR_STORE_PATH", str(vector_dir))
    monkeypatch.setenv("EMBEDDING_BACKEND", "local")
    # run_ingest resolves paths via ROOT env — patch by setting absolute paths works
    # because _resolve_under_root keeps absolute paths as-is.
    summary = run_ingest(from_processed=True, embedding_backend="local")
    assert summary.ok, summary.smoke_failures
    assert summary.mode == "from_processed"
    assert summary.schemes_in_facts == 5
    assert summary.chunks_indexed and summary.chunks_indexed >= 30
    assert summary.smoke_ok is True
    assert (processed / "ingest_log.json").is_file()
    assert (processed / "facts.json").is_file()
    assert (processed / "chunks.jsonl").is_file()
    assert (vector_dir / "embeddings.npy").is_file()
    assert (vector_dir / "chunks_meta.jsonl").is_file()


def test_run_ingest_smoke_only_against_repo_index():
    """Uses the project's existing Phase 1 vector store when present."""
    vector_dir = ROOT / "data" / "vector_store"
    if not (vector_dir / "embeddings.npy").is_file() and not (vector_dir / "index.faiss").is_file():
        return
    if not (vector_dir / "chunks_meta.jsonl").is_file():
        return
    smoke = run_smoke_checks(vector_dir=vector_dir)
    assert smoke.ok, smoke.failures
    assert set(smoke.scheme_ids_expected).issubset(set(smoke.scheme_ids_found))
