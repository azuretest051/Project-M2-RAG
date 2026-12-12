"""Chat orchestration: PII → classify → retrieve → generate → guard → persist."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from backend.classifier import classify
from backend.config import Settings, get_settings
from backend.generate import DraftAnswer, generate_answer
from backend.guard import guard_response, safe_fallback
from backend.pii_patterns import PII_REJECTION_MESSAGE, contains_pii, find_pii_categories
from backend.retrieve import retrieve
from backend.threads import ThreadStore, get_thread_store

logger = logging.getLogger(__name__)


@dataclass
class ChatResponse:
    thread_id: str
    role: str
    content: str
    citation_url: str | None
    source_date: str | None
    intent: str
    rejected: bool = False
    pii_categories: list[str] | None = None
    clarify_kind: str | None = None
    clarify_options: list[dict[str, str]] | None = None
    latency_ms: float | None = None
    client_message_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "thread_id": self.thread_id,
            "role": self.role,
            "content": self.content,
            "citation_url": self.citation_url,
            "source_date": self.source_date,
            "intent": self.intent,
        }
        if self.rejected:
            payload["rejected"] = True
            if self.pii_categories:
                payload["pii_categories"] = self.pii_categories
        if self.clarify_kind:
            payload["clarify_kind"] = self.clarify_kind
            payload["clarify_options"] = self.clarify_options or []
        if self.latency_ms is not None:
            payload["latency_ms"] = self.latency_ms
        if self.client_message_id:
            payload["client_message_id"] = self.client_message_id
        return payload


def _title_from(text: str, limit: int = 48) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1].rstrip() + "…"


def _response_from_message(
    thread_id: str,
    message: Any,
    *,
    rejected: bool = False,
    pii_categories: list[str] | None = None,
    latency_ms: float | None = None,
    client_message_id: str | None = None,
) -> ChatResponse:
    clarify_kind = None
    clarify_options = None
    if message.meta:
        import json

        try:
            meta = json.loads(message.meta)
        except ValueError:
            meta = {}
        clarify_kind = meta.get("clarify_kind")
        clarify_options = meta.get("clarify_options")
    return ChatResponse(
        thread_id=thread_id,
        role=message.role,
        content=message.content,
        citation_url=message.citation_url,
        source_date=message.source_date,
        intent=message.intent or "OUT_OF_SCOPE",
        rejected=rejected,
        pii_categories=pii_categories,
        clarify_kind=clarify_kind,
        clarify_options=clarify_options,
        latency_ms=latency_ms,
        client_message_id=client_message_id,
    )


def handle_user_message(
    thread_id: str,
    message: str,
    *,
    settings: Settings | None = None,
    store: ThreadStore | None = None,
    client_message_id: str | None = None,
) -> ChatResponse:
    """Run the full Phase 2 pipeline for one user message."""
    settings = settings or get_settings()
    store = store or get_thread_store(settings)
    t0 = time.perf_counter()

    thread = store.get_thread(thread_id)
    if thread is None:
        raise KeyError(f"Thread not found: {thread_id}")

    text = (message or "").strip()
    if not text:
        raise ValueError("message must not be empty")

    # Idempotent retry: same client_message_id returns the prior assistant reply
    if client_message_id:
        prior = store.find_by_client_message_id(thread_id, client_message_id)
        if prior is not None:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            logger.info(
                "idempotent hit thread=%s client_message_id=%s latency_ms=%.1f",
                thread_id,
                client_message_id,
                latency_ms,
            )
            return _response_from_message(
                thread_id,
                prior,
                latency_ms=latency_ms,
                client_message_id=client_message_id,
            )

    # 1) PII hard reject — do not persist raw user text
    if contains_pii(text):
        categories = find_pii_categories(text)
        logger.info("PII rejected for thread=%s categories=%s", thread_id, categories)
        assistant = store.add_message(
            thread_id=thread_id,
            role="assistant",
            content=PII_REJECTION_MESSAGE,
            citation_url=None,
            source_date=None,
            intent="PII",
            meta={"client_message_id": client_message_id} if client_message_id else None,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return ChatResponse(
            thread_id=thread_id,
            role="assistant",
            content=assistant.content,
            citation_url=None,
            source_date=None,
            intent="PII",
            rejected=True,
            pii_categories=categories,
            latency_ms=latency_ms,
            client_message_id=client_message_id,
        )

    # 2) Classify
    classification = classify(text)

    # Persist user message only after PII clear
    store.add_message(
        thread_id=thread_id,
        role="user",
        content=text,
        intent=classification.intent,
        meta={"client_message_id": client_message_id} if client_message_id else None,
    )
    if thread.title == "New chat":
        store.rename_thread(thread_id, _title_from(text))

    # 3) Retrieve → generate → guard (with timeout / empty-index safety)
    try:
        retrieval = retrieve(text, classification, settings=settings)
    except Exception as exc:
        logger.warning("retrieval failed (%s); treating as empty", type(exc).__name__)
        from backend.retrieve import RetrievalResult

        retrieval = RetrievalResult(path="empty")

    draft = generate_answer(text, classification, retrieval, settings=settings)

    # Clarifying questions carry no citation/footer and bypass the answer guard
    if draft.intent == "CLARIFY":
        store.add_message(
            thread_id=thread_id,
            role="assistant",
            content=draft.content,
            citation_url=None,
            source_date=None,
            intent="CLARIFY",
            meta={
                "clarify_kind": retrieval.clarify_kind or "scheme",
                "clarify_options": retrieval.clarify_options,
                **({"client_message_id": client_message_id} if client_message_id else {}),
            },
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        logger.info(
            "chat intent=CLARIFY path=%s latency_ms=%.1f",
            retrieval.path,
            latency_ms,
        )
        return ChatResponse(
            thread_id=thread_id,
            role="assistant",
            content=draft.content,
            citation_url=None,
            source_date=None,
            intent="CLARIFY",
            clarify_kind=retrieval.clarify_kind or "scheme",
            clarify_options=retrieval.clarify_options,
            latency_ms=latency_ms,
            client_message_id=client_message_id,
        )

    guarded = guard_response(draft, sources_path=settings.sources_file)

    if classification.intent == "FACTUAL" and not guarded.ok:
        retry_citation = draft.citation_url
        if not retry_citation and retrieval.chunks:
            retry_citation = retrieval.chunks[0].get("source_url")
        retry_date = draft.source_date
        if not retry_date and retrieval.chunks:
            retry_date = str(retrieval.chunks[0].get("fetched_at") or "")[:10] or None
        retry_draft = DraftAnswer(
            content=draft.content,
            citation_url=retry_citation,
            source_date=retry_date,
            intent=draft.intent,
        )
        guarded = guard_response(
            retry_draft,
            allow_retry_hint=False,
            sources_path=settings.sources_file,
        )
        if not guarded.ok:
            guarded = safe_fallback(intent="OUT_OF_SCOPE", source_date=draft.source_date)

    intent_out = classification.intent
    if guarded.converted_to_refusal and classification.intent == "FACTUAL":
        intent_out = "ADVISORY"

    store.add_message(
        thread_id=thread_id,
        role="assistant",
        content=guarded.content,
        citation_url=guarded.citation_url,
        source_date=guarded.source_date,
        intent=intent_out,
        meta={"client_message_id": client_message_id} if client_message_id else None,
    )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    # Structured ops log — never include raw user text / PII
    logger.info(
        "chat intent=%s path=%s score=%s margin=%s guard_ok=%s guard_notes=%s "
        "retrieval_hit=%s latency_ms=%.1f",
        intent_out,
        retrieval.path,
        retrieval.score,
        retrieval.margin,
        guarded.ok,
        guarded.notes,
        bool(retrieval.chunks),
        latency_ms,
    )
    if latency_ms > settings.latency_warn_ms:
        logger.warning(
            "slow_response latency_ms=%.1f warn_ms=%s intent=%s path=%s",
            latency_ms,
            settings.latency_warn_ms,
            intent_out,
            retrieval.path,
        )

    return ChatResponse(
        thread_id=thread_id,
        role="assistant",
        content=guarded.content,
        citation_url=guarded.citation_url,
        source_date=guarded.source_date,
        intent=intent_out,
        latency_ms=latency_ms,
        client_message_id=client_message_id,
    )
