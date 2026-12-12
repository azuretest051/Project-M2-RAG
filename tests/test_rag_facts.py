"""Phase 2 RAG / API path tests (structured-first retrieval)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings, reset_settings_cache
from backend.main import app
from backend.orchestrator import handle_user_message
from backend.threads import ThreadStore

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    reset_settings_cache()
    s = Settings(
        sqlite_path=str(tmp_path / "threads.db"),
        vector_store_path=str(ROOT / "data" / "vector_store"),
        processed_data_path=str(ROOT / "data" / "processed"),
        sources_path=str(ROOT / "ingestion" / "sources.yaml"),
        retrieval_top_k=3,
        embedding_backend="local",
    )
    return s


@pytest.fixture()
def store(settings: Settings) -> ThreadStore:
    return ThreadStore(settings.db_path)


def test_factual_expense_ratio_path_a(settings: Settings, store: ThreadStore):
    thread = store.create_thread(title="faq")
    reply = handle_user_message(
        thread.id,
        "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?",
        settings=settings,
        store=store,
    )
    assert reply.intent == "FACTUAL"
    assert "0.73%" in reply.content
    assert reply.citation_url
    assert "hdfc-mid-cap-fund" in reply.citation_url
    assert "Last updated from sources:" in reply.content
    assert reply.source_date == "2026-11-29"


def test_cross_scheme_trap_uses_correct_urls(settings: Settings, store: ThreadStore):
    thread = store.create_thread()
    mid = handle_user_message(
        thread.id,
        "What is the expense ratio of HDFC Mid Cap?",
        settings=settings,
        store=store,
    )
    small = handle_user_message(
        thread.id,
        "What is the expense ratio of HDFC Small Cap?",
        settings=settings,
        store=store,
    )
    assert "0.73%" in mid.content
    assert "0.79%" in small.content
    assert mid.citation_url != small.citation_url
    assert "mid-cap" in (mid.citation_url or "")
    assert "small-cap" in (small.citation_url or "")


def test_advisory_refusal_has_educational_link(settings: Settings, store: ThreadStore):
    thread = store.create_thread()
    reply = handle_user_message(
        thread.id,
        "Should I invest in HDFC Mid Cap Fund?",
        settings=settings,
        store=store,
    )
    assert reply.intent == "ADVISORY"
    assert "investment advice" in reply.content.lower()
    assert reply.citation_url
    assert "amfiindia.com" in reply.citation_url or "sebi.gov.in" in reply.citation_url


def test_performance_returns_factsheet_only(settings: Settings, store: ThreadStore):
    thread = store.create_thread()
    reply = handle_user_message(
        thread.id,
        "What are the 3-year returns of HDFC Large Cap?",
        settings=settings,
        store=store,
    )
    assert reply.intent == "PERFORMANCE"
    assert "factsheet" in reply.content.lower()
    assert reply.citation_url
    assert "factsheets" in reply.citation_url
    assert not re.search(r"\b\d+(\.\d+)?%\b", reply.content.split("Source:")[0])


def test_pii_rejected_and_not_persisted(settings: Settings, store: ThreadStore):
    thread = store.create_thread()
    pii_text = "My PAN is ABCDE1234F — what is the SIP?"
    reply = handle_user_message(thread.id, pii_text, settings=settings, store=store)
    assert reply.intent == "PII"
    assert reply.rejected
    messages = store.list_messages(thread.id)
    assert all(m.content != pii_text for m in messages)
    assert any(m.intent == "PII" and m.role == "assistant" for m in messages)


def test_health_and_chat_api(settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # Point API at temp sqlite while keeping corpus paths
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "api-threads.db"))
    monkeypatch.setenv("VECTOR_STORE_PATH", str(ROOT / "data" / "vector_store"))
    monkeypatch.setenv("PROCESSED_DATA_PATH", str(ROOT / "data" / "processed"))
    reset_settings_cache()

    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert "index_ready" in body
    assert body["chunk_count"] >= 30

    created = client.post("/api/threads", json={"title": "api-test"})
    assert created.status_code == 200
    thread_id = created.json()["id"]

    chat = client.post(
        f"/api/threads/{thread_id}/messages",
        json={"message": "What is the minimum SIP for HDFC Multi Cap Fund?"},
    )
    assert chat.status_code == 200
    payload = chat.json()
    assert payload["intent"] == "FACTUAL"
    assert "₹100" in payload["content"] or "100" in payload["content"]
    assert payload["citation_url"]

    history = client.get(f"/api/threads/{thread_id}/messages")
    assert history.status_code == 200
    assert len(history.json()["messages"]) >= 2
