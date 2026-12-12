"""Phase 1 Tasks 3–5 — facts store, chunker, and local embed/index tests."""

from __future__ import annotations

import json
from pathlib import Path

from ingestion.chunk import build_chunks, chunks_from_facts
from ingestion.embed_index import build_index, search
from ingestion.facts import build_facts

ROOT = Path(__file__).resolve().parents[1]


def _sample_extractions() -> list[dict]:
    return [
        {
            "role": "seed",
            "scheme_id": "hdfc-mid-cap-fund-direct-growth",
            "scheme_name": "HDFC Mid Cap Fund - Direct Growth",
            "source_url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            "fetched_at": "2026-11-29",
            "fields": {
                "expense_ratio": "0.73%",
                "exit_load": "Exit load of 1% if redeemed within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY Midcap 150 Total Return Index",
                "statements_process": None,
            },
        },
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
        {
            "role": "process_doc",
            "doc_id": "download-statements-capital-gains",
            "source_url": "https://www.hdfcfund.com",
            "fetched_at": "2026-11-29",
            "fields": {
                "statements_process": "HDFC Mutual Fund provides investor e-services including account statement download."
            },
        },
    ]


def test_build_facts_prefers_official_and_skips_groww_citation(tmp_path: Path):
    processed = tmp_path / "processed"
    processed.mkdir()
    extractions_path = processed / "extractions.jsonl"
    with extractions_path.open("w", encoding="utf-8") as fh:
        for row in _sample_extractions():
            fh.write(json.dumps(row) + "\n")

    result = build_facts(
        processed_dir=processed,
        extractions_path=extractions_path,
        sources_path=ROOT / "ingestion" / "sources.yaml",
        write_output=True,
    )
    assert result.facts_path
    payload = result.payload
    schemes = {s["scheme_id"]: s for s in payload["schemes"]}
    mid = schemes["hdfc-mid-cap-fund-direct-growth"]
    assert mid["expense_ratio"] == "0.73%"
    assert mid["source_url"].startswith("https://www.hdfcfund.com/")
    assert "groww.in" not in mid["source_url"]
    assert mid["field_provenance"]["expense_ratio"]["origin_role"] == "official_scheme_page"
    assert mid["benchmark"].startswith("NIFTY Midcap 150 Index")

    # factsheets_index must not appear as a scheme row
    assert all(s.get("scheme_id") for s in payload["schemes"])

    process = payload["process_facts"]
    primary = [p for p in process if p["priority"] == "primary"][0]
    assert "amfiindia.com" in primary["source_url"]
    secondary = [p for p in process if p["priority"] == "secondary"]
    assert secondary
    assert payload["factsheet_pointer"]["source_url"].endswith("/factsheets")


def test_chunks_one_per_scheme_field_and_provenance():
    facts = {
        "amc": "HDFC",
        "schemes": [
            {
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "scheme_name": "HDFC Mid Cap Fund - Direct Growth",
                "expense_ratio": "0.73%",
                "exit_load": "Exit Load of 1.00% if redeemed within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY Midcap 150 Index (Total Returns Index)",
                "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
                "fetched_at": "2026-11-29",
            }
        ],
        "process_facts": [
            {
                "doc_id": "download-statements-capital-gains",
                "field_type": "statements_process",
                "value": "CAS via CAMS and KFintech; also MF Central.",
                "source_url": "https://www.amfiindia.com/online-center/download-cas",
                "fetched_at": "2026-11-29",
                "priority": "primary",
            },
            {
                "doc_id": "download-statements-capital-gains",
                "field_type": "statements_process",
                "value": "HDFC homepage note",
                "source_url": "https://www.hdfcfund.com",
                "fetched_at": "2026-11-29",
                "priority": "secondary",
            },
        ],
        "factsheet_pointer": {
            "field_type": "factsheet_link",
            "source_url": "https://www.hdfcfund.com/mutual-funds/factsheets",
            "fetched_at": "2026-11-29",
        },
    }
    chunks = chunks_from_facts(facts)
    # 6 scheme fields + 1 process + 1 factsheet
    assert len(chunks) == 8
    expense = next(c for c in chunks if c.field_type == "expense_ratio")
    assert "0.73%" in expense.text
    assert "hdfc-mid-cap-fund-direct-growth" in expense.text
    assert expense.source_url.startswith("https://www.hdfcfund.com/")
    assert expense.fetched_at == "2026-11-29"
    assert expense.doc_id.endswith("::expense_ratio")
    # Secondary process note not indexed
    assert all(
        c.field_type != "statements_process" or "homepage note" not in (c.value or "").lower()
        for c in chunks
    )
    assert any(c.field_type == "factsheet_link" for c in chunks)


def test_build_index_local_smoke(tmp_path: Path):
    processed = tmp_path / "processed"
    vector_dir = tmp_path / "vector_store"
    processed.mkdir()

    facts = {
        "amc": "HDFC",
        "schemes": [
            {
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "scheme_name": "HDFC Mid Cap Fund - Direct Growth",
                "expense_ratio": "0.73%",
                "exit_load": "Exit Load of 1.00% if redeemed within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "NIFTY Midcap 150 Index (Total Returns Index)",
                "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
                "fetched_at": "2026-11-29",
            },
            {
                "scheme_id": "hdfc-small-cap-fund-direct-growth",
                "scheme_name": "HDFC Small Cap Fund - Direct Growth",
                "expense_ratio": "0.79%",
                "exit_load": "Exit Load of 1.00% within 1 year.",
                "min_sip": "₹100",
                "lock_in": "Not applicable",
                "riskometer": "Very High",
                "benchmark": "BSE 250 SmallCap Index (Total Returns Index)",
                "source_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-small-cap-fund/regular",
                "fetched_at": "2026-11-29",
            },
        ],
        "process_facts": [],
        "factsheet_pointer": {
            "field_type": "factsheet_link",
            "source_url": "https://www.hdfcfund.com/mutual-funds/factsheets",
            "fetched_at": "2026-11-29",
        },
    }
    (processed / "facts.json").write_text(json.dumps(facts), encoding="utf-8")
    chunk_result = build_chunks(processed_dir=processed, write_output=True)
    assert chunk_result.chunk_count >= 12

    index_result = build_index(
        processed_dir=processed,
        vector_dir=vector_dir,
        backend="local",
        run_smoke=True,
    )
    assert index_result.chunk_count == chunk_result.chunk_count
    assert (vector_dir / "embeddings.npy").is_file()
    assert (vector_dir / "chunks_meta.jsonl").is_file()
    assert index_result.embedding_backend == "local"

    hits = search(
        "expense ratio HDFC Mid Cap Fund Direct Growth",
        top_k=3,
        vector_dir=vector_dir,
        backend="local",
    )
    assert hits
    assert hits[0]["field_type"] == "expense_ratio"
    assert hits[0]["scheme_id"] == "hdfc-mid-cap-fund-direct-growth"
    assert hits[0]["source_url"]
    assert hits[0]["fetched_at"]
