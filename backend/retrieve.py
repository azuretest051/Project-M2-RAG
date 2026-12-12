"""Retriever for the 32-chunk FAQ corpus: rule-based scheme, structured-first."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.classifier import FIELD_OPTIONS, SCHEME_NAMES, Classification
from backend.config import Settings, get_settings
from ingestion.chunk import load_chunks
from ingestion.embed_index import (
    META_NAME,
    embed_texts,
    embed_texts_local,
    load_vector_store,
)

logger = logging.getLogger(__name__)

RetrievalPath = Literal["structured", "process", "factsheet", "vector", "clarify", "empty"]


@dataclass
class RetrievalResult:
    chunks: list[dict[str, Any]] = field(default_factory=list)
    path: RetrievalPath = "empty"
    scheme_id: str | None = None
    field_type: str | None = None
    score: float | None = None
    margin: float | None = None
    clarify_kind: Literal["scheme", "field"] | None = None
    clarify_options: list[dict[str, str]] = field(default_factory=list)


def _load_meta(settings: Settings) -> list[dict[str, Any]]:
    meta_path = settings.vector_dir / META_NAME
    if meta_path.is_file():
        return load_chunks(meta_path)
    chunks_path = settings.processed_dir / "chunks.jsonl"
    if chunks_path.is_file():
        return load_chunks(chunks_path)
    return []


def find_chunk(
    meta: list[dict[str, Any]],
    *,
    scheme_id: str | None = None,
    field_type: str | None = None,
) -> dict[str, Any] | None:
    """Return the first chunk matching scheme/field filters.

    When ``scheme_id`` is omitted, prefer global rows (null scheme) for
    process/factsheet pointers before falling back to any field match.
    """
    if field_type is None and scheme_id is None:
        return dict(meta[0]) if meta else None

    exact: list[dict[str, Any]] = []
    field_only: list[dict[str, Any]] = []
    for row in meta:
        if field_type is not None and row.get("field_type") != field_type:
            continue
        if scheme_id is not None:
            if row.get("scheme_id") == scheme_id:
                exact.append(row)
            continue
        # scheme_id is None → prefer global (process / factsheet) rows
        if row.get("scheme_id") in (None, ""):
            exact.append(row)
        else:
            field_only.append(row)
    hit = exact[0] if exact else (field_only[0] if field_only else None)
    return dict(hit) if hit else None


def _filter_meta(
    meta: list[dict[str, Any]],
    *,
    scheme_id: str | None,
    field_type: str | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in meta:
        if scheme_id is not None and row.get("scheme_id") != scheme_id:
            continue
        if field_type is not None and row.get("field_type") != field_type:
            continue
        out.append(row)
    return out


def _embed_query(
    query: str,
    *,
    backend: str,
    model: str | None,
    dim: int,
) -> Any:
    import numpy as np

    if backend == "local":
        return embed_texts_local([query], dim=dim)
    if backend == "bge":
        matrix, _, _ = embed_texts([query], backend="bge", model=model, is_query=True)
        return matrix
    matrix, _, _ = embed_texts([query], backend="openai", model=model)
    return matrix


def _vector_search_filtered(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    settings: Settings,
    top_k: int,
) -> list[dict[str, Any]]:
    if not candidates:
        return []

    try:
        index, meta, manifest = load_vector_store(settings.vector_dir)
    except FileNotFoundError:
        logger.warning("Vector store missing; structured-only retrieval")
        return candidates[:top_k]

    backend = str(manifest.get("embedding_backend") or "local")
    model = manifest.get("embedding_model")
    dim = int(manifest.get("dim") or 384)
    q = _embed_query(query, backend=backend, model=model, dim=dim)

    # Map vector_id → candidate
    by_id = {
        int(c["vector_id"]): c
        for c in candidates
        if c.get("vector_id") is not None
    }
    if not by_id:
        # Meta without vector ids (chunks.jsonl only) — keyword fallback order
        return candidates[:top_k]

    # Score full index then keep filtered ids
    scores, ids = index.search(q, len(meta))
    hits: list[dict[str, Any]] = []
    for score, idx in zip(scores[0].tolist(), ids[0].tolist()):
        idx_i = int(idx)
        if idx_i not in by_id:
            continue
        row = dict(by_id[idx_i])
        row["score"] = float(score)
        hits.append(row)
        if len(hits) >= top_k:
            break
    return hits


_FIELD_PHRASES = {ft: suffix for ft, _label, suffix in FIELD_OPTIONS}


def _scheme_options(
    scheme_ids: tuple[str, ...] | list[str] | None = None,
    field_type: str | None = None,
) -> list[dict[str, str]]:
    """Clickable scheme choices; ``query`` is a complete, self-contained question."""
    ids = list(scheme_ids) if scheme_ids else list(SCHEME_NAMES)
    phrase = _FIELD_PHRASES.get(field_type or "")
    options: list[dict[str, str]] = []
    for sid in ids:
        name = SCHEME_NAMES.get(sid)
        if not name:
            continue
        query = f"What is the {phrase} for {name}?" if phrase else f"Tell me about {name}"
        options.append({"label": name, "query": query, "scheme_id": sid})
    return options


def _field_options(scheme_id: str | None) -> list[dict[str, str]]:
    name = SCHEME_NAMES.get(scheme_id or "", "this scheme")
    return [
        {"label": label, "query": f"What is the {suffix} for {name}?", "field_type": ft}
        for ft, label, suffix in FIELD_OPTIONS
    ]


def retrieve(
    query: str,
    classification: Classification,
    *,
    settings: Settings | None = None,
    top_k: int | None = None,
) -> RetrievalResult:
    """Retrieve chunks: scheme is resolved by rules; dense search only picks the field.

    Paths (see implementation-plan.md, Phase 2 Task 3):
    A structured, B process, C factsheet, D scheme-filtered dense,
    E/F clarify (scheme missing / ambiguous / generic query).
    """
    settings = settings or get_settings()
    k = top_k or settings.retrieval_top_k
    meta = _load_meta(settings)
    scheme_id = classification.scheme_id
    field_type = classification.field_type

    # Classifier already decided the scheme is missing/ambiguous
    if classification.intent == "CLARIFY":
        return RetrievalResult(
            path="clarify",
            field_type=field_type,
            clarify_kind="scheme",
            clarify_options=_scheme_options(classification.candidate_scheme_ids, field_type),
        )

    # Path C — PERFORMANCE
    if classification.intent == "PERFORMANCE" or field_type == "factsheet_link":
        chunk = find_chunk(meta, field_type="factsheet_link")
        return RetrievalResult(
            chunks=[chunk] if chunk else [],
            path="factsheet",
            scheme_id=scheme_id,
            field_type="factsheet_link",
        )

    # Path B — statements process
    if field_type == "statements_process":
        chunk = find_chunk(meta, field_type="statements_process")
        return RetrievalResult(
            chunks=[chunk] if chunk else [],
            path="process",
            scheme_id=scheme_id,
            field_type=field_type,
        )

    # Path A — scheme + field structured hit
    if scheme_id and field_type:
        chunk = find_chunk(meta, scheme_id=scheme_id, field_type=field_type)
        if chunk:
            return RetrievalResult(
                chunks=[chunk],
                path="structured",
                scheme_id=scheme_id,
                field_type=field_type,
            )
        # Asked scheme/field pair is not indexed: say so, never substitute another field
        return RetrievalResult(path="empty", scheme_id=scheme_id, field_type=field_type)

    # Path E — field known (or several schemes) but scheme unresolved → clarify scheme
    if scheme_id is None and field_type:
        return RetrievalResult(
            path="clarify",
            field_type=field_type,
            clarify_kind="scheme",
            clarify_options=_scheme_options(classification.candidate_scheme_ids, field_type),
        )

    # Path F — neither scheme nor field: unfiltered dense only to detect off-topic queries
    if scheme_id is None:
        scoped = [r for r in meta if r.get("scheme_id")]
        hits = _vector_search_filtered(query, scoped, settings=settings, top_k=k)
        top_score = hits[0].get("score") if hits else None
        if top_score is None or top_score < settings.retrieval_out_of_scope_score:
            return RetrievalResult(path="empty")
        return RetrievalResult(
            path="clarify",
            score=float(top_score),
            clarify_kind="scheme",
            clarify_options=_scheme_options(classification.candidate_scheme_ids),
        )

    # Path D — scheme known, field unknown: rank only within that scheme's chunks
    candidates = _filter_meta(meta, scheme_id=scheme_id, field_type=None)
    hits = _vector_search_filtered(query, candidates, settings=settings, top_k=k)
    if not hits or hits[0].get("score") is None:
        return RetrievalResult(
            path="clarify",
            scheme_id=scheme_id,
            clarify_kind="field",
            clarify_options=_field_options(scheme_id),
        )
    top_score = float(hits[0]["score"])
    margin = top_score - float(hits[1]["score"]) if len(hits) > 1 else top_score
    if top_score >= settings.retrieval_min_score and margin >= settings.retrieval_min_margin:
        return RetrievalResult(
            chunks=hits,
            path="vector",
            scheme_id=scheme_id,
            field_type=hits[0].get("field_type"),
            score=top_score,
            margin=margin,
        )
    return RetrievalResult(
        path="clarify",
        scheme_id=scheme_id,
        score=top_score,
        margin=margin,
        clarify_kind="field",
        clarify_options=_field_options(scheme_id),
    )


def index_ready(settings: Settings | None = None) -> tuple[bool, dict[str, Any]]:
    """Return whether the vector/chunk store is ready for queries."""
    settings = settings or get_settings()
    info: dict[str, Any] = {
        "vector_dir": str(settings.vector_dir),
        "chunk_count": 0,
        "embedding_backend": None,
        "embedding_model": None,
    }
    meta_path = settings.vector_dir / META_NAME
    manifest_path = settings.vector_dir / "manifest.json"
    chunks_path = settings.processed_dir / "chunks.jsonl"

    if manifest_path.is_file():
        import json

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        info["embedding_backend"] = manifest.get("embedding_backend")
        info["embedding_model"] = manifest.get("embedding_model")
        info["chunk_count"] = int(manifest.get("chunk_count") or 0)
        info["dim"] = manifest.get("dim")
        ready = info["chunk_count"] > 0 and (
            (settings.vector_dir / "embeddings.npy").is_file() or meta_path.is_file()
        )
        return ready, info

    if chunks_path.is_file():
        rows = load_chunks(chunks_path)
        info["chunk_count"] = len(rows)
        return bool(rows), info

    return False, info
