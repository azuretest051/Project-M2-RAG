"""Facts-only answer generation (templates first; optional LLM fallback)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from backend.classifier import FIELD_OPTIONS, SCHEME_NAMES, Classification
from backend.config import Settings, get_settings, resolve_llm_api_key
from backend.prompts import load_prompt, render_template
from backend.retrieve import RetrievalResult
from ingestion.sources import educational_url_for, load_sources

logger = logging.getLogger(__name__)

FIELD_ANSWER_LABELS: dict[str, str] = {
    "expense_ratio": "expense ratio (Direct plan TER)",
    "exit_load": "exit load",
    "min_sip": "minimum SIP amount",
    "lock_in": "lock-in period",
    "riskometer": "riskometer classification",
    "benchmark": "benchmark",
}


@dataclass
class DraftAnswer:
    content: str
    citation_url: str | None
    source_date: str | None
    intent: str
    used_llm: bool = False


def _today() -> str:
    return date.today().isoformat()


def _factsheet_url(settings: Settings) -> str:
    data = load_sources(settings.sources_file)
    amc = data.get("amc") or {}
    return str(amc.get("factsheets_index") or "https://www.hdfcfund.com/mutual-funds/factsheets")


def _chunk_date(chunk: dict[str, Any] | None) -> str:
    if chunk and chunk.get("fetched_at"):
        return str(chunk["fetched_at"])[:10]
    return _today()


def _chunk_url(chunk: dict[str, Any] | None, fallback: str) -> str:
    if chunk and chunk.get("source_url"):
        return str(chunk["source_url"])
    return fallback


def render_refusal(
    *,
    intent: str = "ADVISORY",
    source_date: str | None = None,
    settings: Settings | None = None,
) -> DraftAnswer:
    settings = settings or get_settings()
    url = educational_url_for(intent, settings.sources_file)
    content = render_template(
        "refusal",
        educational_url=url,
        source_date=source_date or _today(),
    )
    return DraftAnswer(
        content=content,
        citation_url=url,
        source_date=source_date or _today(),
        intent=intent,
    )


def render_clarification(
    *,
    classification: Classification,
    retrieval: RetrievalResult,
) -> DraftAnswer:
    """Ask a clarifying question. Deliberately has no citation or footer."""
    if retrieval.clarify_kind == "field":
        scheme = SCHEME_NAMES.get(retrieval.scheme_id or "", "that scheme")
        labels = ", ".join(label.lower() for _, label, _ in FIELD_OPTIONS)
        content = (
            f"Which fact would you like for {scheme}? "
            f"I can share the {labels}."
        )
    else:
        names = ", ".join(opt["label"] for opt in retrieval.clarify_options)
        field = FIELD_ANSWER_LABELS.get(retrieval.field_type or "", "")
        topic = f"the {field}" if field else "that"
        content = f"Which scheme do you mean? I can look up {topic} for: {names}."
    return DraftAnswer(
        content=content,
        citation_url=None,
        source_date=None,
        intent="CLARIFY",
    )


def render_performance(
    *,
    chunk: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> DraftAnswer:
    settings = settings or get_settings()
    url = _chunk_url(chunk, _factsheet_url(settings))
    source_date = _chunk_date(chunk)
    content = render_template(
        "performance",
        factsheet_url=url,
        source_date=source_date,
    )
    return DraftAnswer(
        content=content,
        citation_url=url,
        source_date=source_date,
        intent="PERFORMANCE",
    )


def render_structured_fact(chunk: dict[str, Any]) -> DraftAnswer:
    """Template a Path-A fact answer without calling an LLM."""
    scheme = chunk.get("scheme_name") or chunk.get("scheme_id") or "the scheme"
    field_type = str(chunk.get("field_type") or "")
    label = FIELD_ANSWER_LABELS.get(field_type, field_type.replace("_", " "))
    # Strip a trailing period so templating doesn't produce ".."
    value = str(chunk.get("value") or "").rstrip().rstrip(".")
    url = str(chunk.get("source_url") or "")
    source_date = _chunk_date(chunk)

    if field_type == "exit_load":
        # Keep official wording but stay within ~2 sentences before citation/footer.
        body = f"For {scheme}, the exit load is as follows: {value}."
    elif field_type == "statements_process":
        body = (
            "Investors can download a Consolidated Account Statement (CAS) via CAMS, "
            "KFintech, or MF Central as described in the official AMFI guidance."
        )
        url = str(chunk.get("source_url") or url)
    else:
        body = f"The {label} for {scheme} is {value}."

    content = f"{body} Source: {url}\nLast updated from sources: {source_date}"
    return DraftAnswer(
        content=content,
        citation_url=url,
        source_date=source_date,
        intent="FACTUAL",
        used_llm=False,
    )


def render_process_fact(chunk: dict[str, Any]) -> DraftAnswer:
    url = str(chunk.get("source_url") or "https://www.amfiindia.com/online-center/download-cas")
    source_date = _chunk_date(chunk)
    content = (
        "You can request a Consolidated Account Statement (CAS) electronically via CAMS, "
        f"KFintech, or MF Central. Source: {url}\n"
        f"Last updated from sources: {source_date}"
    )
    return DraftAnswer(
        content=content,
        citation_url=url,
        source_date=source_date,
        intent="FACTUAL",
    )


def render_missing_context(
    *,
    classification: Classification,
    settings: Settings | None = None,
) -> DraftAnswer:
    settings = settings or get_settings()
    url = educational_url_for("OUT_OF_SCOPE", settings.sources_file)
    source_date = _today()
    content = (
        "I don’t have that fact in the curated HDFC Mutual Fund sources for this assistant. "
        f"See: {url}\n"
        f"Last updated from sources: {source_date}"
    )
    return DraftAnswer(
        content=content,
        citation_url=url,
        source_date=source_date,
        intent=classification.intent,
    )


def _format_context(
    chunks: list[dict[str, Any]],
    *,
    max_chars: int,
) -> str:
    """Compact context for Groq TPM/TPD budgets — one short block per chunk."""
    parts: list[str] = []
    for i, chunk in enumerate(chunks, start=1):
        text = str(chunk.get("text") or "").strip()
        if len(text) > max_chars:
            text = text[: max_chars - 1].rstrip() + "…"
        value = str(chunk.get("value") or "").strip()
        if len(value) > 180:
            value = value[:179].rstrip() + "…"
        parts.append(
            f"[{i}] {chunk.get('scheme_name') or chunk.get('scheme_id')} | "
            f"{chunk.get('field_type')}\n"
            f"value: {value}\n"
            f"text: {text}\n"
            f"url: {chunk.get('source_url')}\n"
            f"as_of: {str(chunk.get('fetched_at') or '')[:10]}"
        )
    return "\n\n".join(parts)


def _llm_generate(query: str, chunks: list[dict[str, Any]], settings: Settings) -> str | None:
    api_key = resolve_llm_api_key(settings)
    if not api_key or not chunks:
        return None
    try:
        from openai import OpenAI

        client_kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": float(settings.llm_timeout_seconds),
        }
        if settings.openai_base_url:
            client_kwargs["base_url"] = settings.openai_base_url
        client = OpenAI(**client_kwargs)

        # Prefer top hit only — extra chunks burn input tokens for little gain on FAQ facts.
        context_chunks = chunks[: max(1, settings.llm_context_chunks)]
        system = load_prompt("factual_system")
        # Cap question length so long paste attempts cannot inflate prompt tokens.
        q = query.strip()
        if len(q) > 240:
            q = q[:239].rstrip() + "…"
        user = (
            f"Q: {q}\n\n"
            f"Context:\n{_format_context(context_chunks, max_chars=settings.llm_context_chars)}\n\n"
            "Answer from context only (≤3 sentences + Source URL + Last updated line)."
        )
        response = client.chat.completions.create(
            model=settings.llm_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0,
            max_tokens=int(settings.llm_max_tokens),
        )
        return (response.choices[0].message.content or "").strip()
    except Exception as exc:
        logger.warning("LLM generation failed (%s); using template fallback", type(exc).__name__)
        return None


def _template_from_top_chunk(chunk: dict[str, Any]) -> DraftAnswer:
    field_type = chunk.get("field_type")
    if field_type == "statements_process":
        return render_process_fact(chunk)
    if field_type == "factsheet_link":
        return render_performance(chunk=chunk)
    if field_type in FIELD_ANSWER_LABELS:
        return render_structured_fact(chunk)
    url = _chunk_url(chunk, "")
    source_date = _chunk_date(chunk)
    text = str(chunk.get("text") or chunk.get("value") or "").strip()
    # Keep to roughly one sentence of substance
    sentence = re.split(r"(?<=[.!?])\s+", text)[0] if text else "No matching fact found."
    content = f"{sentence} Source: {url}\nLast updated from sources: {source_date}"
    return DraftAnswer(
        content=content,
        citation_url=url or None,
        source_date=source_date,
        intent="FACTUAL",
    )


def generate_answer(
    query: str,
    classification: Classification,
    retrieval: RetrievalResult,
    *,
    settings: Settings | None = None,
) -> DraftAnswer:
    """Produce a draft answer for the orchestrator / guard."""
    settings = settings or get_settings()

    if classification.intent in {"ADVISORY", "OUT_OF_SCOPE"}:
        return render_refusal(intent=classification.intent, settings=settings)

    if classification.intent == "CLARIFY" or retrieval.path == "clarify":
        return render_clarification(classification=classification, retrieval=retrieval)

    if classification.intent == "PERFORMANCE" or retrieval.path == "factsheet":
        chunk = retrieval.chunks[0] if retrieval.chunks else None
        return render_performance(chunk=chunk, settings=settings)

    if not retrieval.chunks:
        return render_missing_context(classification=classification, settings=settings)

    top = retrieval.chunks[0]
    if retrieval.path in {"structured", "process"}:
        if top.get("field_type") == "statements_process":
            return render_process_fact(top)
        return render_structured_fact(top)

    # Vector fallback: template known FAQ fields (no Groq call). LLM only for free-text chunks.
    field_type = str(top.get("field_type") or "")
    if field_type in FIELD_ANSWER_LABELS or field_type in {"statements_process", "factsheet_link"}:
        return _template_from_top_chunk(top)

    llm_text = _llm_generate(query, retrieval.chunks, settings)
    if llm_text:
        return DraftAnswer(
            content=llm_text,
            citation_url=_chunk_url(top, ""),
            source_date=_chunk_date(top),
            intent="FACTUAL",
            used_llm=True,
        )
    return _template_from_top_chunk(top)
