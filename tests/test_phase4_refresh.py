"""Phase 4 refresh / upsert / reliability tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from backend.classifier import classify
from backend.config import Settings, reset_settings_cache
from backend.orchestrator import handle_user_message
from backend.threads import ThreadStore
from ingestion.chunk import Chunk, upsert_chunks_by_doc_id
from ingestion.fetch import FetchTarget, fetch_url
from ingestion.sources import is_allowlisted_citation_url

ROOT = Path(__file__).resolve().parents[1]


def test_ranking_queries_are_advisory():
    assert classify("Which fund has the lowest expense ratio?").intent == "ADVISORY"
    assert classify("Which HDFC scheme has the highest returns?").intent == "ADVISORY"
    assert classify("Rank these funds by risk").intent == "ADVISORY"


def test_citation_allowlist():
    assert is_allowlisted_citation_url(
        "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular"
    )
    assert is_allowlisted_citation_url("https://www.amfiindia.com/investor-corner/knowledge-center")
    assert not is_allowlisted_citation_url("https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth")
    assert not is_allowlisted_citation_url("https://evil.example/blog")


def test_chunk_upsert_by_doc_id_keeps_latest():
    a = Chunk(
        doc_id="s::expense_ratio",
        scheme_id="s",
        scheme_name="S",
        field_type="expense_ratio",
        text="old",
        source_url="https://www.hdfcfund.com/a",
        fetched_at="2026-01-01",
        value="1%",
        content_hash="aaa",
    )
    b = Chunk(
        doc_id="s::expense_ratio",
        scheme_id="s",
        scheme_name="S",
        field_type="expense_ratio",
        text="new",
        source_url="https://www.hdfcfund.com/a",
        fetched_at="2026-12-01",
        value="2%",
        content_hash="bbb",
    )
    out = upsert_chunks_by_doc_id([a, b])
    assert len(out) == 1
    assert out[0].value == "2%"
    assert out[0].fetched_at == "2026-12-01"


def test_fetch_reuses_unchanged_content(tmp_path: Path):
    body = b"<html><body>stable page</body></html>"
    digest = hashlib.sha256(body).hexdigest()
    raw_name = f"20260101T000000Z_demo_official-scheme-page_{digest[:8]}.html"
    raw_path = tmp_path / raw_name
    raw_path.write_bytes(body)
    # Seed a prior manifest so identity lookup works
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "ok": True,
                        "url": "https://example.test/scheme",
                        "role": "official_scheme_page",
                        "scheme_id": "demo",
                        "doc_id": None,
                        "content_hash": digest,
                        "raw_path": raw_path.as_posix(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    target = FetchTarget(
        url="https://example.test/scheme",
        role="official_scheme_page",
        scheme_id="demo",
        scheme_name="Demo",
    )
    with httpx.Client(transport=transport) as client:
        from ingestion.fetch import _load_prior_by_identity

        prior = _load_prior_by_identity(tmp_path)
        first = fetch_url(
            client,
            target,
            raw_dir=tmp_path,
            run_timestamp="20261210T010000Z",
            fetched_at="2026-12-10",
            prior_by_identity=prior,
        )
    assert first.ok
    assert first.reused is True
    assert first.fetched_at == "2026-12-10"
    assert first.content_hash == digest
    # No second timestamped raw file created for the same hash
    html_files = list(tmp_path.glob("*.html"))
    assert len(html_files) == 1


def test_idempotent_client_message_id(tmp_path: Path):
    reset_settings_cache()
    settings = Settings(
        sqlite_path=str(tmp_path / "threads.db"),
        vector_store_path=str(ROOT / "data" / "vector_store"),
        processed_data_path=str(ROOT / "data" / "processed"),
        sources_path=str(ROOT / "ingestion" / "sources.yaml"),
    )
    store = ThreadStore(settings.db_path)
    thread = store.create_thread()
    a = handle_user_message(
        thread.id,
        "What is the expense ratio of HDFC Mid Cap?",
        settings=settings,
        store=store,
        client_message_id="msg-1",
    )
    b = handle_user_message(
        thread.id,
        "What is the expense ratio of HDFC Mid Cap?",
        settings=settings,
        store=store,
        client_message_id="msg-1",
    )
    assert a.content == b.content
    # Only one user + one assistant for the first send; idempotent replay adds nothing
    messages = store.list_messages(thread.id)
    assert sum(1 for m in messages if m.role == "user") == 1
    assert sum(1 for m in messages if m.role == "assistant") == 1
