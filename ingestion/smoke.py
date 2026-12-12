"""Phase 1 Task 7 — retrieval smoke checks against the vector index.

Checks:
- Expense-ratio query for one scheme returns the correct chunk + official URL
- All allowlisted schemes are present in the index
- Every chunk has ``source_url`` and ``fetched_at``
- Three sample queries return scheme-relevant top hits
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from ingestion.embed_index import load_vector_store, search
from ingestion.sources import DEFAULT_SOURCES_PATH, list_scheme_ids

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]

SMOKE_QUERIES: list[dict[str, Any]] = [
    {
        # Task 7 hard check: expense ratio → correct chunk + URL (top hit)
        "query": "What is the expense ratio for HDFC Mid Cap Fund Direct Growth?",
        "scheme_id": "hdfc-mid-cap-fund-direct-growth",
        "field_type": "expense_ratio",
        "require_top1": True,
    },
    {
        "query": "What is the exit load for HDFC Small Cap Fund - Direct Growth?",
        "scheme_id": "hdfc-small-cap-fund-direct-growth",
        "field_type": "exit_load",
        "require_top1": False,
    },
    {
        "query": "What is the minimum SIP amount for HDFC Large Cap Fund - Direct Growth?",
        "scheme_id": "hdfc-large-cap-fund-direct-growth",
        "field_type": "min_sip",
        "require_top1": False,
    },
]


@dataclass
class SmokeCheckResult:
    """Outcome of index smoke checks."""

    ok: bool = False
    scheme_ids_expected: list[str] = field(default_factory=list)
    scheme_ids_found: list[str] = field(default_factory=list)
    missing_schemes: list[str] = field(default_factory=list)
    provenance_ok: bool = False
    provenance_failures: list[str] = field(default_factory=list)
    query_results: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    chunk_count: int = 0
    vector_dir: str | None = None


def _load_env() -> None:
    env_path = ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    else:
        load_dotenv(ROOT / ".env.example")


def _resolve_under_root(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return p


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def run_smoke_checks(
    *,
    vector_dir: Path | str | None = None,
    sources_path: Path | str | None = None,
    top_k: int = 3,
) -> SmokeCheckResult:
    """Validate the populated vector store against Phase 1 exit criteria."""
    _load_env()
    if vector_dir is None:
        vector_dir = _resolve_under_root(os.getenv("VECTOR_STORE_PATH", "data/vector_store"))
    else:
        vector_dir = _resolve_under_root(vector_dir)

    result = SmokeCheckResult(vector_dir=_display_path(vector_dir))
    expected = list_scheme_ids(sources_path or DEFAULT_SOURCES_PATH)
    result.scheme_ids_expected = expected

    try:
        _index, meta, manifest = load_vector_store(vector_dir)
    except FileNotFoundError as exc:
        result.failures.append(str(exc))
        return result

    result.chunk_count = len(meta)
    backend = manifest.get("embedding_backend")

    # Provenance on every chunk
    prov_failures: list[str] = []
    for i, chunk in enumerate(meta):
        doc_id = chunk.get("doc_id") or f"#{i}"
        if not chunk.get("source_url"):
            prov_failures.append(f"{doc_id}: missing source_url")
        if not chunk.get("fetched_at"):
            prov_failures.append(f"{doc_id}: missing fetched_at")
    result.provenance_failures = prov_failures
    result.provenance_ok = not prov_failures
    if prov_failures:
        result.failures.extend(prov_failures[:10])
        if len(prov_failures) > 10:
            result.failures.append(f"... and {len(prov_failures) - 10} more provenance issues")

    # All 5 schemes present
    found = sorted(
        {
            str(c["scheme_id"])
            for c in meta
            if c.get("scheme_id")
        }
    )
    result.scheme_ids_found = found
    missing = [sid for sid in expected if sid not in found]
    result.missing_schemes = missing
    if missing:
        result.failures.append(f"Missing schemes in index: {', '.join(missing)}")

    # Sample retrievals (expense ratio top-1 + two scheme-relevant queries)
    for spec in SMOKE_QUERIES:
        query = str(spec["query"])
        want_scheme = str(spec["scheme_id"])
        want_field = str(spec["field_type"])
        require_top1 = bool(spec.get("require_top1", False))
        hits = search(
            query,
            top_k=top_k,
            vector_dir=vector_dir,
            backend=backend,
        )
        top = hits[0] if hits else {}

        def _valid_citation(row: dict[str, Any]) -> bool:
            url = str(row.get("source_url") or "")
            return bool(url) and "groww.in" not in url.lower()

        matched = next(
            (
                h
                for h in hits
                if h.get("scheme_id") == want_scheme
                and h.get("field_type") == want_field
                and _valid_citation(h)
            ),
            None,
        )
        if require_top1:
            ok_hit = (
                bool(hits)
                and top.get("scheme_id") == want_scheme
                and top.get("field_type") == want_field
                and _valid_citation(top)
            )
            chosen = top if ok_hit else top
        else:
            # Prefer exact field in top-k; otherwise accept scheme-relevant top hit
            ok_hit = matched is not None or (
                bool(hits)
                and top.get("scheme_id") == want_scheme
                and _valid_citation(top)
            )
            chosen = matched or top

        entry = {
            "query": query,
            "ok": ok_hit,
            "expected_scheme_id": want_scheme,
            "expected_field_type": want_field,
            "require_top1": require_top1,
            "top_doc_id": chosen.get("doc_id") if chosen else None,
            "top_scheme_id": chosen.get("scheme_id") if chosen else None,
            "top_field_type": chosen.get("field_type") if chosen else None,
            "top_source_url": chosen.get("source_url") if chosen else None,
            "score": chosen.get("score") if chosen else None,
        }
        result.query_results.append(entry)
        if not ok_hit:
            result.failures.append(
                f"Query failed: {query!r} → got "
                f"{top.get('doc_id')} / {top.get('source_url')}"
            )
        else:
            logger.info(
                "Smoke OK: %r → %s (%s)",
                query,
                entry.get("top_doc_id"),
                entry.get("top_source_url"),
            )

    result.ok = not result.failures
    return result


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = run_smoke_checks()
    print(f"Smoke checks: {'PASS' if result.ok else 'FAIL'} ({result.vector_dir})")
    print(f"  chunks={result.chunk_count}")
    print(
        f"  schemes={len(result.scheme_ids_found)}/{len(result.scheme_ids_expected)} "
        f"provenance_ok={result.provenance_ok}"
    )
    for entry in result.query_results:
        status = "OK" if entry["ok"] else "FAIL"
        print(
            f"  [{status}] {entry['query']!r} → {entry.get('top_doc_id')} "
            f"url={entry.get('top_source_url')}"
        )
    for failure in result.failures:
        print(f"  FAIL: {failure}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
