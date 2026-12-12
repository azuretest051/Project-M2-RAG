"""Embed chunks and persist a vector index with provenance metadata.

Phase 1 Task 5 / Phase 2 re-embed:
- Embed with OpenAI, local ``bge-small-en-v1.5``, or deterministic hash fallback
- Upsert into FAISS under ``data/vector_store/`` when available
- Always also persist ``embeddings.npy`` (numpy cosine fallback if FAISS DLL is blocked)
- Persist provenance metadata on every vector
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from dotenv import load_dotenv

from ingestion.chunk import CHUNKS_NAME, load_chunks

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROCESSED_DIR = ROOT / "data" / "processed"
DEFAULT_VECTOR_DIR = ROOT / "data" / "vector_store"

INDEX_NAME = "index.faiss"
EMBEDDINGS_NAME = "embeddings.npy"
META_NAME = "chunks_meta.jsonl"
MANIFEST_NAME = "manifest.json"
LOCAL_DIM = 384
BGE_MODEL_DEFAULT = "BAAI/bge-small-en-v1.5"
BGE_QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "

_bge_model_cache: dict[str, Any] = {}


def _try_import_faiss():
    """Return faiss module or None when unavailable / blocked by OS policy."""
    try:
        import faiss  # type: ignore

        # Force native load; some installs import until first Index use
        _ = faiss.IndexFlatIP
        return faiss
    except Exception as exc:  # ImportError, OSError, DLL policy blocks, etc.
        logger.warning("FAISS unavailable (%s); using numpy vector store", exc)
        return None


@dataclass
class IndexResult:
    """Summary of an embed/index run."""

    vector_dir: str | None = None
    chunk_count: int = 0
    embedding_backend: str | None = None
    embedding_model: str | None = None
    dim: int | None = None
    smoke_hits: list[dict[str, Any]] = field(default_factory=list)


def _load_env() -> None:
    env_path = ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    else:
        load_dotenv(ROOT / ".env.example")


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def _resolve_under_root(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return p


def _bge_available() -> bool:
    try:
        import importlib.util

        if importlib.util.find_spec("fastembed") is not None:
            return True
        if importlib.util.find_spec("sentence_transformers") is not None:
            return True
    except Exception:
        return False
    return False


def resolve_embedding_backend(explicit: str | None = None) -> str:
    """Return ``openai``, ``bge``, or ``local``.

    Preference when unset: OpenAI (if key) → bge-small (if installed) → hash local.
    """
    if explicit:
        chosen = explicit.strip().lower()
        if chosen in {"openai", "bge", "local"}:
            return chosen
        raise ValueError(f"Unsupported embedding backend: {explicit}")
    configured = (os.getenv("EMBEDDING_BACKEND") or "").strip().lower()
    if configured in {"openai", "bge", "local"}:
        return configured
    if (os.getenv("OPENAI_API_KEY") or "").strip():
        return "openai"
    if _bge_available():
        return "bge"
    return "local"


def _load_bge_fastembed(model_name: str):
    """Lazy-load FastEmbed ONNX BGE (preferred on Windows without VC++/Torch)."""
    cache_key = f"fastembed::{model_name}"
    if cache_key in _bge_model_cache:
        return _bge_model_cache[cache_key]
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=model_name)
    _bge_model_cache[cache_key] = model
    return model


def _load_bge_sentence_transformer(model_name: str):
    """Lazy-load SentenceTransformer BGE when Torch works."""
    cache_key = f"st::{model_name}"
    if cache_key in _bge_model_cache:
        return _bge_model_cache[cache_key]
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(model_name)
    _bge_model_cache[cache_key] = model
    return model


def embed_texts_bge(
    texts: Sequence[str],
    *,
    model: str | None = None,
    is_query: bool = False,
) -> np.ndarray:
    """Embed via local ``BAAI/bge-small-en-v1.5``.

    Tries FastEmbed (ONNX) first, then sentence-transformers. bge-large is rejected.
    """
    model_name = model or os.getenv("EMBEDDING_MODEL") or BGE_MODEL_DEFAULT
    if "large" in model_name.lower() and "bge" in model_name.lower():
        raise ValueError(
            f"bge-large is intentionally unsupported for this corpus; use {BGE_MODEL_DEFAULT}"
        )
    payload = list(texts)
    if is_query:
        payload = [f"{BGE_QUERY_INSTRUCTION}{t}" for t in payload]

    # Prefer ONNX FastEmbed — avoids Torch + VC++ redistributable issues on Windows.
    try:
        fe_model = _load_bge_fastembed(model_name)
        vectors = list(fe_model.embed(payload))
        matrix = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms
    except Exception as fe_exc:
        logger.warning("FastEmbed BGE unavailable (%s); trying sentence-transformers", fe_exc)

    try:
        st_model = _load_bge_sentence_transformer(model_name)
        matrix = np.asarray(
            st_model.encode(payload, normalize_embeddings=True, show_progress_bar=False),
            dtype=np.float32,
        )
        return matrix
    except Exception as st_exc:
        raise RuntimeError(
            "BGE backend requires fastembed or a working sentence-transformers/Torch install. "
            f"FastEmbed/ST errors led here. Last ST error: {st_exc}"
        ) from st_exc


def _tokenize(texts: Sequence[str]) -> list[str]:
    out: list[str] = []
    for text in texts:
        tokens = re.findall(r"[a-z0-9%₹.+-]+", (text or "").lower())
        out.append(" ".join(tokens))
    return out


_FIELD_BOOST_TOKENS = {
    "expense",
    "ratio",
    "ter",
    "direct",
    "exit",
    "load",
    "minimum",
    "sip",
    "lock",
    "lock-in",
    "riskometer",
    "risk",
    "benchmark",
    "factsheet",
    "statements",
    "cas",
}


def embed_texts_local(texts: Sequence[str], *, dim: int = LOCAL_DIM) -> np.ndarray:
    """Deterministic hashing embedder for offline / no-API development.

    Good enough for keyword-ish FAQ smoke retrieval; replace with OpenAI in
    production by setting ``OPENAI_API_KEY`` (and optionally ``EMBEDDING_BACKEND=openai``).
    """
    matrix = np.zeros((len(texts), dim), dtype=np.float32)
    for i, text in enumerate(_tokenize(texts)):
        if not text:
            continue
        toks = text.split()
        for token in toks:
            weight = 2.5 if token in _FIELD_BOOST_TOKENS or "hdfc-" in token else 1.0
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            # Use several bytes for denser features
            for offset in range(0, 16, 4):
                idx = int.from_bytes(digest[offset : offset + 4], "little") % dim
                sign = 1.0 if digest[(offset // 4) % len(digest)] % 2 == 0 else -1.0
                matrix[i, idx] += sign * weight
        # Also hash bigrams lightly (heavier for field-ish pairs)
        for a, b in zip(toks, toks[1:]):
            digest = hashlib.sha256(f"{a}_{b}".encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            pair_weight = 1.5 if (a in _FIELD_BOOST_TOKENS or b in _FIELD_BOOST_TOKENS) else 0.5
            matrix[i, idx] += pair_weight
    # L2 normalize for cosine via inner product
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def embed_texts_openai(
    texts: Sequence[str],
    *,
    model: str | None = None,
    batch_size: int = 64,
) -> np.ndarray:
    """Embed via OpenAI embeddings API."""
    from openai import OpenAI

    api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for EMBEDDING_BACKEND=openai")

    model = model or os.getenv("EMBEDDING_MODEL") or "text-embedding-3-small"
    client_kwargs: dict[str, Any] = {"api_key": api_key}
    base_url = (os.getenv("OPENAI_BASE_URL") or "").strip()
    if base_url:
        client_kwargs["base_url"] = base_url
    client = OpenAI(**client_kwargs)

    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = list(texts[start : start + batch_size])
        response = client.embeddings.create(model=model, input=batch)
        # Ensure order by index
        ordered = sorted(response.data, key=lambda row: row.index)
        vectors.extend([row.embedding for row in ordered])

    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def embed_texts(
    texts: Sequence[str],
    *,
    backend: str | None = None,
    model: str | None = None,
    is_query: bool = False,
) -> tuple[np.ndarray, str, str]:
    """Embed texts; returns (matrix, backend_used, model_name)."""
    chosen = resolve_embedding_backend(backend)
    if chosen == "openai":
        model_name = model or os.getenv("EMBEDDING_MODEL") or "text-embedding-3-small"
        matrix = embed_texts_openai(texts, model=model_name)
        return matrix, "openai", model_name
    if chosen == "bge":
        model_name = model or os.getenv("EMBEDDING_MODEL") or BGE_MODEL_DEFAULT
        # Allow EMBEDDING_MODEL=text-embedding-3-small in .env while backend=bge
        if not model_name.lower().startswith("baai/") and "bge" not in model_name.lower():
            model_name = BGE_MODEL_DEFAULT
        matrix = embed_texts_bge(texts, model=model_name, is_query=is_query)
        return matrix, "bge", model_name
    model_name = f"local-hash-{LOCAL_DIM}"
    matrix = embed_texts_local(texts, dim=LOCAL_DIM)
    return matrix, "local", model_name


@dataclass
class NumpyVectorIndex:
    """Brute-force cosine (inner-product on L2-normalized vectors) index."""

    matrix: np.ndarray

    def search(self, queries: np.ndarray, top_k: int) -> tuple[np.ndarray, np.ndarray]:
        if self.matrix.size == 0:
            empty_scores = np.zeros((queries.shape[0], 0), dtype=np.float32)
            empty_ids = np.zeros((queries.shape[0], 0), dtype=np.int64)
            return empty_scores, empty_ids
        sims = queries @ self.matrix.T
        k = min(top_k, self.matrix.shape[0])
        # argpartition then sort the top-k slice for stable ranking
        idx_part = np.argpartition(-sims, kth=k - 1, axis=1)[:, :k]
        row_ids = np.arange(queries.shape[0])[:, None]
        top_scores = np.take_along_axis(sims, idx_part, axis=1)
        order = np.argsort(-top_scores, axis=1)
        ids = np.take_along_axis(idx_part, order, axis=1).astype(np.int64)
        scores = np.take_along_axis(top_scores, order, axis=1).astype(np.float32)
        return scores, ids


def save_index(
    *,
    vector_dir: Path,
    matrix: np.ndarray,
    chunks: Sequence[dict[str, Any]],
    backend: str,
    model: str,
    dim: int,
) -> dict[str, Any]:
    """Persist embeddings (+ optional FAISS file) and chunk provenance."""
    vector_dir.mkdir(parents=True, exist_ok=True)
    embeddings_path = vector_dir / EMBEDDINGS_NAME
    meta_path = vector_dir / META_NAME
    manifest_path = vector_dir / MANIFEST_NAME
    index_path = vector_dir / INDEX_NAME

    np.save(embeddings_path, matrix.astype(np.float32, copy=False))

    index_backend = "numpy"
    faiss = _try_import_faiss()
    if faiss is not None:
        try:
            index = faiss.IndexFlatIP(dim)
            index.add(matrix.astype(np.float32, copy=False))
            faiss.write_index(index, str(index_path))
            index_backend = "faiss"
        except Exception as exc:
            logger.warning("Could not write FAISS index (%s); numpy store only", exc)
            if index_path.is_file():
                try:
                    index_path.unlink()
                except OSError:
                    pass
    elif index_path.is_file():
        # Stale FAISS file from a prior machine/session — keep embeddings.npy as source of truth
        logger.info("Leaving existing %s in place but search will use embeddings.npy", INDEX_NAME)

    with meta_path.open("w", encoding="utf-8") as fh:
        for i, chunk in enumerate(chunks):
            row = dict(chunk)
            row["vector_id"] = i
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    manifest = {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "chunk_count": len(chunks),
        "embedding_backend": backend,
        "embedding_model": model,
        "dim": dim,
        "index_backend": index_backend,
        "embeddings_path": _display_path(embeddings_path),
        "index_path": _display_path(index_path) if index_backend == "faiss" else None,
        "meta_path": _display_path(meta_path),
        "metric": "inner_product_cosine",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def load_vector_store(
    vector_dir: Path | str | None = None,
) -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
    """Load vector index (FAISS or numpy) + chunk metadata + manifest."""
    _load_env()
    if vector_dir is None:
        vector_dir = _resolve_under_root(os.getenv("VECTOR_STORE_PATH", "data/vector_store"))
    else:
        vector_dir = _resolve_under_root(vector_dir)

    embeddings_path = vector_dir / EMBEDDINGS_NAME
    index_path = vector_dir / INDEX_NAME
    meta_path = vector_dir / META_NAME
    manifest_path = vector_dir / MANIFEST_NAME

    if not meta_path.is_file():
        raise FileNotFoundError(f"Vector store metadata not found under {vector_dir}")
    if not embeddings_path.is_file() and not index_path.is_file():
        raise FileNotFoundError(f"Vector store not found under {vector_dir}")

    meta = load_chunks(meta_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}

    # Prefer embeddings.npy (works even when FAISS DLL is blocked)
    if embeddings_path.is_file():
        matrix = np.load(embeddings_path)
        return NumpyVectorIndex(matrix=matrix.astype(np.float32, copy=False)), meta, manifest

    faiss = _try_import_faiss()
    if faiss is None:
        raise FileNotFoundError(
            f"embeddings.npy missing and FAISS unavailable under {vector_dir}; re-run ingest"
        )
    index = faiss.read_index(str(index_path))
    return index, meta, manifest


def search(
    query: str,
    *,
    top_k: int | None = None,
    vector_dir: Path | str | None = None,
    backend: str | None = None,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """Embed query and return top-k chunks with scores."""
    _load_env()
    if top_k is None:
        top_k = int(os.getenv("RETRIEVAL_TOP_K") or "5")

    index, meta, manifest = load_vector_store(vector_dir)
    store_backend = backend or manifest.get("embedding_backend") or "local"
    store_model = model or manifest.get("embedding_model")
    if store_backend == "local":
        q = embed_texts_local([query], dim=int(manifest.get("dim") or LOCAL_DIM))
    elif store_backend == "bge":
        q, _, _ = embed_texts([query], backend="bge", model=store_model, is_query=True)
    else:
        q, _, _ = embed_texts([query], backend="openai", model=store_model)

    scores, ids = index.search(q, min(top_k, len(meta)))
    hits: list[dict[str, Any]] = []
    for score, idx in zip(scores[0].tolist(), ids[0].tolist()):
        if idx < 0 or idx >= len(meta):
            continue
        row = dict(meta[idx])
        row["score"] = float(score)
        hits.append(row)
    return hits


def build_index(
    *,
    processed_dir: Path | str | None = None,
    vector_dir: Path | str | None = None,
    chunks_path: Path | str | None = None,
    backend: str | None = None,
    model: str | None = None,
    run_smoke: bool = True,
) -> IndexResult:
    """Embed ``chunks.jsonl`` and write FAISS store under ``data/vector_store/``."""
    _load_env()
    if processed_dir is None:
        processed_dir = _resolve_under_root(os.getenv("PROCESSED_DATA_PATH", "data/processed"))
    else:
        processed_dir = _resolve_under_root(processed_dir)

    if vector_dir is None:
        vector_dir = _resolve_under_root(os.getenv("VECTOR_STORE_PATH", "data/vector_store"))
    else:
        vector_dir = _resolve_under_root(vector_dir)

    if chunks_path is None:
        chunks_path = processed_dir / CHUNKS_NAME
    else:
        chunks_path = _resolve_under_root(chunks_path)

    chunks = load_chunks(chunks_path)
    if not chunks:
        raise ValueError(f"No chunks found in {chunks_path}")

    # Upsert by doc_id so a refresh cannot leave duplicate vectors for the same fact
    by_doc: dict[str, dict[str, Any]] = {}
    for row in chunks:
        doc_id = str(row.get("doc_id") or "")
        key = doc_id or f"row-{len(by_doc)}"
        by_doc[key] = row
    chunks = list(by_doc.values())

    texts = [str(c.get("text") or "") for c in chunks]
    matrix, used_backend, used_model = embed_texts(texts, backend=backend, model=model)
    manifest = save_index(
        vector_dir=vector_dir,
        matrix=matrix,
        chunks=chunks,
        backend=used_backend,
        model=used_model,
        dim=int(matrix.shape[1]),
    )

    result = IndexResult(
        vector_dir=_display_path(vector_dir),
        chunk_count=len(chunks),
        embedding_backend=used_backend,
        embedding_model=used_model,
        dim=int(matrix.shape[1]),
    )
    logger.info(
        "Indexed %d chunks (%s / %s, dim=%s) → %s",
        result.chunk_count,
        used_backend,
        used_model,
        result.dim,
        result.vector_dir,
    )

    if run_smoke:
        smoke_queries = [
            "expense ratio HDFC Mid Cap Fund Direct Growth",
            "exit load HDFC Small Cap",
            "minimum SIP HDFC Large Cap",
        ]
        for query in smoke_queries:
            hits = search(
                query,
                top_k=3,
                vector_dir=vector_dir,
                backend=used_backend,
                model=used_model,
            )
            top = hits[0] if hits else {}
            result.smoke_hits.append(
                {
                    "query": query,
                    "top_doc_id": top.get("doc_id"),
                    "top_scheme_id": top.get("scheme_id"),
                    "top_field_type": top.get("field_type"),
                    "top_source_url": top.get("source_url"),
                    "score": top.get("score"),
                }
            )
            logger.info(
                "Smoke '%s' → %s (%s)",
                query,
                top.get("doc_id"),
                top.get("source_url"),
            )

    # Touch manifest with smoke summary
    manifest["smoke"] = result.smoke_hits
    (vector_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = build_index()
    print(
        f"Indexed {result.chunk_count} chunks "
        f"({result.embedding_backend}/{result.embedding_model}, dim={result.dim}) "
        f"→ {result.vector_dir}"
    )
    for hit in result.smoke_hits:
        print(
            f"  smoke: {hit['query']!r} → {hit.get('top_doc_id')} "
            f"field={hit.get('top_field_type')} url={hit.get('top_source_url')}"
        )
    return 0 if result.chunk_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
