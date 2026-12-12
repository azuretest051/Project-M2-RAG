"""Facts-first field chunker for the vector index.

Phase 1 Task 4 — Chunker:
- Emit one chunk per ``(scheme_id, field_type)`` from ``facts.json``
- Template short values into natural-language retrieval text
- Do not index Groww seed pages or sliding-window page splits
- Split ``statements_process`` only when > ~180 tokens
- Optional factsheet pointer chunk for PERFORMANCE routing
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from ingestion.facts import AMC_NAME, FACTS_NAME, SCHEME_CORE_FIELDS

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROCESSED_DIR = ROOT / "data" / "processed"
CHUNKS_NAME = "chunks.jsonl"

# Approximate whitespace token threshold for process-note splits
PROCESS_SPLIT_TOKEN_THRESHOLD = 180

FIELD_LABELS: dict[str, str] = {
    "expense_ratio": "expense ratio (Direct plan TER)",
    "exit_load": "exit load",
    "min_sip": "minimum SIP amount",
    "lock_in": "lock-in period",
    "riskometer": "riskometer / risk level",
    "benchmark": "benchmark",
    "statements_process": "statements / capital-gains download process",
    "factsheet_link": "official factsheet link",
}


@dataclass
class Chunk:
    """One embeddable chunk with provenance metadata."""

    doc_id: str
    scheme_id: str | None
    scheme_name: str | None
    field_type: str
    text: str
    source_url: str
    fetched_at: str
    amc: str = AMC_NAME
    value: str | None = None
    content_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _content_hash(text: str, value: str | None, source_url: str) -> str:
    payload = f"{text}\n{value or ''}\n{source_url}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def upsert_chunks_by_doc_id(chunks: list[Chunk]) -> list[Chunk]:
    """Keep one chunk per ``doc_id`` (last write wins) to avoid stale duplicates."""
    by_id: dict[str, Chunk] = {}
    for chunk in chunks:
        by_id[chunk.doc_id] = chunk
    return list(by_id.values())


@dataclass
class ChunkResult:
    """Summary of a chunking run."""

    chunks: list[Chunk] = field(default_factory=list)
    chunks_path: str | None = None

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)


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


def _approx_tokens(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def load_facts(path: Path | str) -> dict[str, Any]:
    facts_path = _resolve_under_root(path)
    if not facts_path.is_file():
        raise FileNotFoundError(f"Facts file not found: {facts_path}")
    return json.loads(facts_path.read_text(encoding="utf-8"))


def _scheme_field_text(
    *,
    scheme_name: str,
    scheme_id: str,
    field_type: str,
    value: str,
) -> str:
    label = FIELD_LABELS.get(field_type, field_type.replace("_", " "))
    # Repeat scheme_id + field label so short FAQ queries are not drowned out by
    # long official wording (especially exit_load) under bag-of-words embeddings.
    head = f"{scheme_name} ({scheme_id}). FAQ field: {label}."
    if field_type == "expense_ratio":
        return f"{head} The {label} is {value}."
    if field_type == "exit_load":
        return f"{head} The {label} is: {value}"
    if field_type == "lock_in":
        return f"{head} The {label} is {value}."
    if field_type == "min_sip":
        return f"{head} The {label} is {value}."
    if field_type == "riskometer":
        return f"{head} The {label} is {value}."
    if field_type == "benchmark":
        return f"{head} The {label} is {value}."
    return f"{head} {label}: {value}"


def _split_process_text(text: str) -> list[tuple[str, str]]:
    """Return list of (suffix, segment_text). Split only if over threshold."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return []
    if _approx_tokens(cleaned) <= PROCESS_SPLIT_TOKEN_THRESHOLD:
        return [("", cleaned)]

    # Prefer overview vs portal URLs when a natural break exists
    portal_markers = (
        "The following are the URLs",
        "CAMS:",
        "In addition to the above",
        "MFCentral",
        "MF Central",
    )
    split_at = None
    for marker in portal_markers:
        idx = cleaned.find(marker)
        if idx > 40:
            split_at = idx
            break

    if split_at is None:
        # Midpoint on sentence boundary
        mid = len(cleaned) // 2
        period = cleaned.rfind(". ", 0, mid + 80)
        split_at = period + 1 if period > 40 else mid

    overview = cleaned[:split_at].strip()
    portals = cleaned[split_at:].strip()
    parts: list[tuple[str, str]] = []
    if overview:
        parts.append(("overview", overview))
    if portals:
        parts.append(("portals", portals))
    return parts or [("", cleaned)]


def chunks_from_facts(facts: dict[str, Any]) -> list[Chunk]:
    """Build facts-first chunks from a facts payload."""
    chunks: list[Chunk] = []
    amc = str(facts.get("amc") or AMC_NAME)

    for scheme in facts.get("schemes") or []:
        if not isinstance(scheme, dict):
            continue
        scheme_id = str(scheme.get("scheme_id") or "")
        scheme_name = str(scheme.get("scheme_name") or scheme_id)
        source_url = str(scheme.get("source_url") or "")
        fetched_at = str(scheme.get("fetched_at") or "")
        if not scheme_id or not source_url:
            logger.warning("Skipping scheme without id/source_url: %s", scheme_id or scheme_name)
            continue

        for field_type in SCHEME_CORE_FIELDS:
            value = scheme.get(field_type)
            if value is None or value == "":
                continue
            value_str = str(value)
            text = _scheme_field_text(
                scheme_name=scheme_name,
                scheme_id=scheme_id,
                field_type=field_type,
                value=value_str,
            )
            doc_id = f"{scheme_id}::{field_type}"
            chunks.append(
                Chunk(
                    doc_id=doc_id,
                    scheme_id=scheme_id,
                    scheme_name=scheme_name,
                    field_type=field_type,
                    text=text,
                    source_url=source_url,
                    fetched_at=fetched_at,
                    amc=amc,
                    value=value_str,
                    content_hash=_content_hash(text, value_str, source_url),
                )
            )

    # Process facts: primary AMFI note only for indexing (secondary stays in facts.json)
    for proc in facts.get("process_facts") or []:
        if not isinstance(proc, dict):
            continue
        if str(proc.get("priority") or "primary") != "primary":
            continue
        value = str(proc.get("value") or "").strip()
        if not value:
            continue
        doc_id_base = str(proc.get("doc_id") or "process")
        source_url = str(proc.get("source_url") or "")
        fetched_at = str(proc.get("fetched_at") or "")
        field_type = str(proc.get("field_type") or "statements_process")
        for suffix, segment in _split_process_text(value):
            label = FIELD_LABELS.get(field_type, field_type)
            if suffix:
                text = (
                    f"Mutual fund {label} ({suffix}): {segment}"
                )
                chunk_id = f"{doc_id_base}::{field_type}::{suffix}"
            else:
                text = f"Mutual fund {label}: {segment}"
                chunk_id = f"{doc_id_base}::{field_type}"
            chunks.append(
                Chunk(
                    doc_id=chunk_id,
                    scheme_id=None,
                    scheme_name=None,
                    field_type=field_type,
                    text=text,
                    source_url=source_url,
                    fetched_at=fetched_at,
                    amc=amc,
                    value=segment,
                    content_hash=_content_hash(text, segment, source_url),
                )
            )

    pointer = facts.get("factsheet_pointer")
    if isinstance(pointer, dict) and pointer.get("source_url"):
        note = str(
            pointer.get("note")
            or (
                "Official fund factsheets are published on the HDFC Mutual Fund factsheets index. "
                "This assistant does not calculate or compare returns; refer to the factsheet for performance data."
            )
        )
        text = (
            f"HDFC Mutual Fund ({amc}): official factsheet link for scheme performance and portfolio details. "
            f"{note} Factsheets index: {pointer['source_url']}"
        )
        source_url = str(pointer["source_url"])
        chunks.append(
            Chunk(
                doc_id="hdfc::factsheet_link",
                scheme_id=None,
                scheme_name=None,
                field_type="factsheet_link",
                text=text,
                source_url=source_url,
                fetched_at=str(pointer.get("fetched_at") or ""),
                amc=amc,
                value=source_url,
                content_hash=_content_hash(text, source_url, source_url),
            )
        )

    return upsert_chunks_by_doc_id(chunks)


def build_chunks(
    *,
    processed_dir: Path | str | None = None,
    facts_path: Path | str | None = None,
    write_output: bool = True,
    facts: dict[str, Any] | None = None,
) -> ChunkResult:
    """Load facts.json (or accept payload) and write ``chunks.jsonl``."""
    _load_env()
    if processed_dir is None:
        processed_dir = _resolve_under_root(os.getenv("PROCESSED_DATA_PATH", "data/processed"))
    else:
        processed_dir = _resolve_under_root(processed_dir)

    if facts is None:
        if facts_path is None:
            facts_path = processed_dir / FACTS_NAME
        else:
            facts_path = _resolve_under_root(facts_path)
        facts = load_facts(facts_path)

    chunks = chunks_from_facts(facts)
    result = ChunkResult(chunks=chunks)

    if write_output:
        processed_dir.mkdir(parents=True, exist_ok=True)
        out_path = processed_dir / CHUNKS_NAME
        with out_path.open("w", encoding="utf-8") as fh:
            for chunk in chunks:
                fh.write(json.dumps(chunk.to_dict(), ensure_ascii=False) + "\n")
        result.chunks_path = _display_path(out_path)
        logger.info("Wrote %d chunks → %s", result.chunk_count, result.chunks_path)

    return result


def load_chunks(path: Path | str) -> list[dict[str, Any]]:
    """Load chunks.jsonl."""
    chunks_path = _resolve_under_root(path)
    if not chunks_path.is_file():
        raise FileNotFoundError(f"Chunks file not found: {chunks_path}")
    rows: list[dict[str, Any]] = []
    with chunks_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = build_chunks()
    print(f"Wrote {result.chunk_count} chunks → {result.chunks_path}")
    by_field: dict[str, int] = {}
    schemes: set[str] = set()
    for chunk in result.chunks:
        by_field[chunk.field_type] = by_field.get(chunk.field_type, 0) + 1
        if chunk.scheme_id:
            schemes.add(chunk.scheme_id)
    print(f"  schemes indexed: {len(schemes)}")
    print("  by field:", ", ".join(f"{k}={v}" for k, v in sorted(by_field.items())))
    for chunk in result.chunks[:3]:
        print(f"  sample: {chunk.doc_id} | {chunk.text[:100]}…")
    return 0 if result.chunk_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
