"""Phase 3 tests: clarification flow, thread isolation, UI serving."""

from __future__ import annotations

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
    return Settings(
        sqlite_path=str(tmp_path / "threads.db"),
        vector_store_path=str(ROOT / "data" / "vector_store"),
        processed_data_path=str(ROOT / "data" / "processed"),
        sources_path=str(ROOT / "ingestion" / "sources.yaml"),
    )


@pytest.fixture()
def store(settings: Settings) -> ThreadStore:
    return ThreadStore(settings.db_path)


def test_field_only_question_returns_clarification(settings, store):
    thread = store.create_thread()
    reply = handle_user_message(thread.id, "What is the exit load?", settings=settings, store=store)
    assert reply.intent == "CLARIFY"
    assert reply.citation_url is None
    assert "Last updated" not in reply.content
    assert reply.clarify_kind == "scheme"
    assert len(reply.clarify_options or []) == 5
    # Every option is a self-contained question that now resolves to a real answer
    first = reply.clarify_options[0]
    follow_up = handle_user_message(thread.id, first["query"], settings=settings, store=store)
    assert follow_up.intent == "FACTUAL"
    assert follow_up.citation_url


def test_unlisted_scheme_is_refused_not_guessed(settings, store):
    thread = store.create_thread()
    reply = handle_user_message(
        thread.id, "What is the exit load of HDFC Flexi Cap?", settings=settings, store=store
    )
    assert reply.intent == "OUT_OF_SCOPE"
    assert "Flexi" not in (reply.citation_url or "")


def test_scheme_without_field_clarifies_field(settings, store):
    thread = store.create_thread()
    reply = handle_user_message(thread.id, "Tell me about HDFC Mid Cap", settings=settings, store=store)
    assert reply.intent == "CLARIFY"
    assert reply.clarify_kind == "field"
    assert all("Mid Cap" in opt["query"] for opt in reply.clarify_options or [])


def test_off_topic_is_not_answered_from_unfiltered_top_hit(settings, store):
    thread = store.create_thread()
    reply = handle_user_message(thread.id, "hello there", settings=settings, store=store)
    assert reply.intent != "FACTUAL" or "0." not in reply.content


def test_thread_title_set_from_first_question_and_not_from_pii(settings, store):
    ok = store.create_thread()
    handle_user_message(ok.id, "What is the expense ratio of HDFC Mid Cap?", settings=settings, store=store)
    assert store.get_thread(ok.id).title.startswith("What is the expense ratio")

    pii = store.create_thread()
    handle_user_message(pii.id, "My PAN is ABCDE1234F", settings=settings, store=store)
    assert store.get_thread(pii.id).title == "New chat"


def test_threads_keep_separate_histories(settings, store):
    a = store.create_thread()
    b = store.create_thread()
    handle_user_message(a.id, "What is the expense ratio of HDFC Mid Cap?", settings=settings, store=store)
    handle_user_message(b.id, "What is the minimum SIP of HDFC Large Cap?", settings=settings, store=store)
    a_text = " ".join(m.content for m in store.list_messages(a.id))
    b_text = " ".join(m.content for m in store.list_messages(b.id))
    assert "0.73%" in a_text and "Large Cap" not in a_text
    assert "Large Cap" in b_text and "0.73%" not in b_text
    # A bare follow-up has no memory of the other thread → asks for a scheme
    follow = handle_user_message(b.id, "What is the expense ratio?", settings=settings, store=store)
    assert follow.intent == "CLARIFY"


def test_clarification_options_survive_history_reload(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("VECTOR_STORE_PATH", str(ROOT / "data" / "vector_store"))
    monkeypatch.setenv("PROCESSED_DATA_PATH", str(ROOT / "data" / "processed"))
    reset_settings_cache()
    client = TestClient(app)
    tid = client.post("/api/threads", json={}).json()["id"]
    reply = client.post(f"/api/threads/{tid}/messages", json={"message": "exit load?"}).json()
    assert reply["intent"] == "CLARIFY" and reply["clarify_options"]
    history = client.get(f"/api/threads/{tid}/messages").json()["messages"]
    assert history[-1]["clarify_kind"] == "scheme"
    assert history[-1]["clarify_options"] == reply["clarify_options"]
    titles = [t["title"] for t in client.get("/api/threads").json()["threads"]]
    assert "exit load?" in titles


def test_ui_is_served_with_disclaimer_and_assets(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "ui.db"))
    reset_settings_cache()
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert "Facts-only. No investment advice." in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/api/health").status_code == 200  # API routes not shadowed
