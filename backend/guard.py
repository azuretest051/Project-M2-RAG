"""Response guard: format, citation, footer, and anti-advice checks."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from backend.generate import DraftAnswer, render_refusal
from ingestion.sources import educational_url_for, is_allowlisted_citation_url

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s)>\]]+")
ADVISORY_RE = re.compile(
    r"\b(buy|sell|recommend|should invest|better (fund|scheme)|worth buying|"
    r"good investment|I advise|you should)\b",
    re.I,
)
FOOTER_RE = re.compile(r"Last updated from sources:\s*(\d{4}-\d{2}-\d{2})\s*$", re.I | re.M)


@dataclass
class GuardResult:
    content: str
    citation_url: str | None
    source_date: str | None
    ok: bool
    converted_to_refusal: bool = False
    notes: list[str] | None = None


def _sentence_count(text: str) -> int:
    """Count content sentences excluding the last-updated footer line."""
    body = FOOTER_RE.sub("", text).strip()
    # Drop trailing citation-only fragments for counting substance
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", body) if p.strip()]
    # Filter pure "Source: URL" pseudo-sentences into the previous count budget
    meaningful = []
    for part in parts:
        if part.lower().startswith("source:"):
            continue
        meaningful.append(part)
    return len(meaningful) if meaningful else len(parts)


def _urls(text: str) -> list[str]:
    return URL_RE.findall(text or "")


def _ensure_footer(text: str, source_date: str) -> str:
    cleaned = FOOTER_RE.sub("", text).rstrip()
    return f"{cleaned}\nLast updated from sources: {source_date}"


def _ensure_single_citation(text: str, citation_url: str) -> str:
    urls = _urls(text)
    body = text
    if not urls:
        # Insert citation before footer if present
        footer_match = FOOTER_RE.search(body)
        if footer_match:
            head = body[: footer_match.start()].rstrip()
            footer = body[footer_match.start() :].strip()
            return f"{head} Source: {citation_url}\n{footer}"
        return f"{body.rstrip()} Source: {citation_url}"

    # Keep the preferred citation_url; strip extras
    preferred = citation_url or urls[0]
    # Replace all URLs with preferred once, then collapse duplicates later
    def _sub(_match: re.Match[str]) -> str:
        return preferred

    body = URL_RE.sub(_sub, body)
    # Collapse repeated identical URLs after first occurrence of "Source:"
    seen = False
    out_parts: list[str] = []
    for token in re.split(r"(\s+)", body):
        if URL_RE.fullmatch(token):
            if seen and token == preferred:
                continue
            seen = True
        out_parts.append(token)
    return "".join(out_parts)


def _trim_to_three_sentences(text: str) -> str:
    footer_match = FOOTER_RE.search(text)
    footer = footer_match.group(0) if footer_match else ""
    body = FOOTER_RE.sub("", text).strip()
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", body) if p.strip()]
    if len(parts) <= 3:
        return text if footer_match else text
    trimmed = " ".join(parts[:3])
    if footer:
        return f"{trimmed}\n{footer}"
    return trimmed


def guard_response(
    draft: DraftAnswer,
    *,
    allow_retry_hint: bool = True,
    sources_path: Path | str | None = None,
) -> GuardResult:
    """Validate / repair a draft answer to meet output contracts."""
    notes: list[str] = []
    content = (draft.content or "").strip()
    citation = draft.citation_url
    source_date = draft.source_date or date.today().isoformat()

    if draft.intent in {"ADVISORY", "OUT_OF_SCOPE"}:
        # Ensure refusal template shape
        if ADVISORY_RE.search(content) and "investment advice" not in content.lower():
            refusal = render_refusal(intent=draft.intent, source_date=source_date)
            logger.info("guard failure=converted_advisory_language intent=%s", draft.intent)
            return GuardResult(
                content=refusal.content,
                citation_url=refusal.citation_url,
                source_date=refusal.source_date,
                ok=True,
                converted_to_refusal=True,
                notes=["converted_advisory_language"],
            )

    if ADVISORY_RE.search(content) and draft.intent == "FACTUAL":
        refusal = render_refusal(intent="ADVISORY", source_date=source_date)
        logger.info("guard failure=advisory_language_blocked")
        return GuardResult(
            content=refusal.content,
            citation_url=refusal.citation_url,
            source_date=refusal.source_date,
            ok=True,
            converted_to_refusal=True,
            notes=["advisory_language_blocked"],
        )

    if not citation:
        urls = _urls(content)
        citation = urls[0] if urls else None

    # Citations must resolve to allowlisted official domains (never Groww seeds)
    if citation and not is_allowlisted_citation_url(citation, sources_path):
        notes.append("citation_not_allowlisted")
        logger.info("guard failure=citation_not_allowlisted")
        fallback = educational_url_for("OUT_OF_SCOPE", sources_path)
        if draft.intent in {"ADVISORY", "OUT_OF_SCOPE", "PERFORMANCE"}:
            citation = fallback
        else:
            refusal = render_refusal(intent="OUT_OF_SCOPE", source_date=source_date)
            return GuardResult(
                content=refusal.content,
                citation_url=refusal.citation_url,
                source_date=refusal.source_date,
                ok=False,
                converted_to_refusal=True,
                notes=notes,
            )

    if not citation:
        notes.append("missing_citation")
        # Safe fallback: educational link refusal-style note
        refusal = render_refusal(intent="OUT_OF_SCOPE", source_date=source_date)
        logger.info("guard failure=missing_citation")
        return GuardResult(
            content=refusal.content,
            citation_url=refusal.citation_url,
            source_date=refusal.source_date,
            ok=False,
            converted_to_refusal=True,
            notes=notes,
        )

    content = _ensure_single_citation(content, citation)
    content = _ensure_footer(content, source_date)

    if _sentence_count(content) > 3:
        notes.append("trimmed_sentences")
        content = _trim_to_three_sentences(content)
        content = _ensure_footer(content, source_date)
        content = _ensure_single_citation(content, citation)

    urls = _urls(content)
    unique_urls = list(dict.fromkeys(urls))
    if len(unique_urls) != 1:
        notes.append("citation_normalized")
        # Force single preferred URL
        content = URL_RE.sub(citation, content, count=1)
        # Remove subsequent URLs
        rest = content
        first = True

        def keep_first(match: re.Match[str]) -> str:
            nonlocal first
            if first:
                first = False
                return match.group(0)
            return ""

        content = URL_RE.sub(keep_first, rest)
        content = re.sub(r"[ \t]{2,}", " ", content)
        content = _ensure_footer(content, source_date)

    ok = _sentence_count(content) <= 3 and len(_urls(content)) >= 1
    if not ok and allow_retry_hint:
        notes.append("format_failed")
    return GuardResult(
        content=content.strip(),
        citation_url=citation,
        source_date=source_date,
        ok=ok,
        notes=notes or None,
    )


def safe_fallback(
    *,
    intent: str = "OUT_OF_SCOPE",
    source_date: str | None = None,
) -> GuardResult:
    """Deterministic safe reply when generation/guard fails."""
    draft = render_refusal(intent=intent, source_date=source_date)
    return GuardResult(
        content=draft.content,
        citation_url=draft.citation_url,
        source_date=draft.source_date,
        ok=True,
        converted_to_refusal=True,
        notes=["safe_fallback"],
    )
