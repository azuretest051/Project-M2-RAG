"""Build structured ``facts.json`` from ``extractions.jsonl``.

Phase 1 Task 3 — Structured facts store:
- Prefer ``role=official_scheme_page`` for scheme FAQ fields
- Use Groww ``role=seed`` only as fill-in when an official field is missing
- Never cite Groww as ``source_url``
- Expense ratio comes from structured Direct TER already in extractions
- Lock-in stored as explicit ``Not applicable`` for these non-ELSS schemes
- Process facts: prefer AMFI CAS notes; HDFC homepage is secondary only
- Skip ``factsheets_index`` as a scheme fact row (optional pointer kept separately)
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv

from ingestion.sources import DEFAULT_SOURCES_PATH, load_sources

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROCESSED_DIR = ROOT / "data" / "processed"
EXTRACTIONS_NAME = "extractions.jsonl"
FACTS_NAME = "facts.json"

SCHEME_CORE_FIELDS = (
    "expense_ratio",
    "exit_load",
    "min_sip",
    "lock_in",
    "riskometer",
    "benchmark",
)

AMC_NAME = "HDFC"


@dataclass
class FieldProvenance:
    """Where a single FAQ field value came from."""

    value: str
    origin_role: str  # official_scheme_page | seed | process_doc | allowlist
    origin_url: str | None = None


@dataclass
class SchemeFactRow:
    """One scheme row matching Architecture §6.3 (+ provenance helpers)."""

    scheme_id: str
    scheme_name: str
    amc: str
    expense_ratio: str | None = None
    exit_load: str | None = None
    min_sip: str | None = None
    lock_in: str | None = None
    riskometer: str | None = None
    benchmark: str | None = None
    source_url: str = ""
    fetched_at: str = ""
    field_provenance: dict[str, dict[str, str | None]] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProcessFactRow:
    """Process / statements guidance fact (not scheme-scoped)."""

    doc_id: str
    field_type: str
    value: str
    source_url: str
    fetched_at: str
    priority: str  # primary | secondary
    amc: str = AMC_NAME
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FactsheetPointer:
    """Optional PERFORMANCE routing pointer (not a full FAQ fact row)."""

    field_type: str
    source_url: str
    fetched_at: str
    amc: str = AMC_NAME
    note: str = (
        "Official fund factsheets are published on the HDFC Mutual Fund factsheets index. "
        "This assistant does not calculate or compare returns; refer to the factsheet for performance data."
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FactsBuildResult:
    """Summary of a facts build run."""

    facts_path: str | None = None
    scheme_count: int = 0
    process_fact_count: int = 0
    missing_field_notes: list[str] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)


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


def _host(url: str | None) -> str:
    if not url:
        return ""
    return (urlparse(url).hostname or "").lower()


def _is_amfi_url(url: str | None) -> bool:
    host = _host(url)
    return host == "amfiindia.com" or host.endswith(".amfiindia.com")


def _is_hdfc_url(url: str | None) -> bool:
    host = _host(url)
    return host == "hdfcfund.com" or host.endswith(".hdfcfund.com")


def load_extractions(path: Path | str) -> list[dict[str, Any]]:
    """Load extractions.jsonl into a list of dicts."""
    extractions_path = _resolve_under_root(path)
    if not extractions_path.is_file():
        raise FileNotFoundError(f"Extractions file not found: {extractions_path}")
    rows: list[dict[str, Any]] = []
    with extractions_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def _pick_citation_url(
    *,
    official_doc: dict[str, Any] | None,
    allowlist_official: str | None,
) -> str:
    if official_doc and official_doc.get("source_url"):
        return str(official_doc["source_url"])
    if allowlist_official:
        return allowlist_official
    return ""


def _merge_scheme_fields(
    *,
    scheme_id: str,
    scheme_name: str,
    official: dict[str, Any] | None,
    seed: dict[str, Any] | None,
    allowlist_official_url: str | None,
) -> SchemeFactRow:
    citation_url = _pick_citation_url(
        official_doc=official,
        allowlist_official=allowlist_official_url,
    )
    fetched_at = ""
    if official and official.get("fetched_at"):
        fetched_at = str(official["fetched_at"])
    elif seed and seed.get("fetched_at"):
        fetched_at = str(seed["fetched_at"])

    official_fields = (official or {}).get("fields") or {}
    seed_fields = (seed or {}).get("fields") or {}

    row = SchemeFactRow(
        scheme_id=scheme_id,
        scheme_name=scheme_name
        or (official or {}).get("scheme_name")
        or (seed or {}).get("scheme_name")
        or scheme_id,
        amc=AMC_NAME,
        source_url=citation_url,
        fetched_at=fetched_at,
    )

    for key in SCHEME_CORE_FIELDS:
        value = official_fields.get(key)
        origin_role = "official_scheme_page"
        origin_url = (official or {}).get("source_url")
        if value is None or value == "":
            value = seed_fields.get(key)
            origin_role = "seed"
            origin_url = (seed or {}).get("source_url")
        if key == "lock_in" and (value is None or value == ""):
            value = "Not applicable"
            origin_role = "allowlist"
            origin_url = citation_url
        if value is None or value == "":
            row.missing_fields.append(key)
            continue
        setattr(row, key, str(value))
        row.field_provenance[key] = {
            "origin_role": origin_role,
            "origin_url": str(origin_url) if origin_url else None,
        }

    return row


def _preferred_process_citation(sources: dict[str, Any], doc_id: str) -> str | None:
    for entry in sources.get("process_docs") or []:
        if not isinstance(entry, dict) or entry.get("doc_id") != doc_id:
            continue
        priority = entry.get("citation_priority") or entry.get("urls") or []
        for url in priority:
            if url:
                return str(url)
    return None


def _build_process_facts(
    extractions: list[dict[str, Any]],
    sources: dict[str, Any],
) -> list[ProcessFactRow]:
    process_docs = [d for d in extractions if d.get("role") == "process_doc"]
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for doc in process_docs:
        doc_id = str(doc.get("doc_id") or "process")
        by_doc.setdefault(doc_id, []).append(doc)

    rows: list[ProcessFactRow] = []
    for doc_id, docs in by_doc.items():
        preferred_url = _preferred_process_citation(sources, doc_id)
        amfi_docs = [d for d in docs if _is_amfi_url(str(d.get("source_url") or ""))]
        hdfc_docs = [d for d in docs if _is_hdfc_url(str(d.get("source_url") or ""))]

        primary = None
        if amfi_docs:
            primary = amfi_docs[0]
        elif preferred_url:
            for d in docs:
                if str(d.get("source_url") or "") == preferred_url:
                    primary = d
                    break
        if primary is None and docs:
            primary = docs[0]

        if primary:
            value = ((primary.get("fields") or {}).get("statements_process")) or ""
            if value:
                cite = preferred_url or str(primary.get("source_url") or "")
                # Prefer allowlisted AMFI CAS path over bare homepage when available
                if _is_amfi_url(cite) and preferred_url and _is_amfi_url(preferred_url):
                    cite = preferred_url
                rows.append(
                    ProcessFactRow(
                        doc_id=doc_id,
                        field_type="statements_process",
                        value=str(value).strip(),
                        source_url=cite,
                        fetched_at=str(primary.get("fetched_at") or ""),
                        priority="primary",
                        title=primary.get("title"),
                    )
                )

        # Secondary AMC pointer (HDFC homepage note) — keep for context, not primary citation
        for secondary in hdfc_docs:
            if primary is not None and secondary is primary:
                continue
            value = ((secondary.get("fields") or {}).get("statements_process")) or ""
            if not value:
                continue
            rows.append(
                ProcessFactRow(
                    doc_id=doc_id,
                    field_type="statements_process",
                    value=str(value).strip(),
                    source_url=str(secondary.get("source_url") or ""),
                    fetched_at=str(secondary.get("fetched_at") or ""),
                    priority="secondary",
                    title=secondary.get("title"),
                )
            )

    return rows


def _build_factsheet_pointer(
    extractions: list[dict[str, Any]],
    sources: dict[str, Any],
) -> FactsheetPointer | None:
    amc = sources.get("amc") or {}
    fallback_url = str(amc.get("factsheets_index") or "https://www.hdfcfund.com/mutual-funds/factsheets")
    for doc in extractions:
        if doc.get("role") != "factsheets_index":
            continue
        return FactsheetPointer(
            field_type="factsheet_link",
            source_url=str(doc.get("source_url") or fallback_url),
            fetched_at=str(doc.get("fetched_at") or ""),
        )
    return FactsheetPointer(
        field_type="factsheet_link",
        source_url=fallback_url,
        fetched_at="",
    )


def build_facts(
    *,
    processed_dir: Path | str | None = None,
    extractions_path: Path | str | None = None,
    sources_path: Path | str | None = None,
    write_output: bool = True,
) -> FactsBuildResult:
    """Merge extractions into Architecture §6.3-style ``facts.json``."""
    _load_env()
    if processed_dir is None:
        processed_dir = _resolve_under_root(os.getenv("PROCESSED_DATA_PATH", "data/processed"))
    else:
        processed_dir = _resolve_under_root(processed_dir)

    if extractions_path is None:
        extractions_path = processed_dir / EXTRACTIONS_NAME
    else:
        extractions_path = _resolve_under_root(extractions_path)

    sources = load_sources(sources_path or DEFAULT_SOURCES_PATH)
    extractions = load_extractions(extractions_path)

    official_by_scheme: dict[str, dict[str, Any]] = {}
    seed_by_scheme: dict[str, dict[str, Any]] = {}
    for doc in extractions:
        scheme_id = doc.get("scheme_id")
        if not scheme_id:
            continue
        role = doc.get("role")
        if role == "official_scheme_page" and scheme_id not in official_by_scheme:
            official_by_scheme[str(scheme_id)] = doc
        elif role == "seed" and scheme_id not in seed_by_scheme:
            seed_by_scheme[str(scheme_id)] = doc

    allowlist_urls: dict[str, str] = {}
    scheme_names: dict[str, str] = {}
    for scheme in sources.get("schemes") or []:
        if not isinstance(scheme, dict) or not scheme.get("scheme_id"):
            continue
        sid = str(scheme["scheme_id"])
        scheme_names[sid] = str(scheme.get("scheme_name") or sid)
        official = (scheme.get("official_urls") or {}).get("scheme_page")
        if official:
            allowlist_urls[sid] = str(official)

    scheme_ids = [str(s["scheme_id"]) for s in (sources.get("schemes") or []) if s.get("scheme_id")]
    # Also include any extracted schemes not in allowlist (defensive)
    for sid in list(official_by_scheme) + list(seed_by_scheme):
        if sid not in scheme_ids:
            scheme_ids.append(sid)

    scheme_rows: list[SchemeFactRow] = []
    missing_notes: list[str] = []
    for scheme_id in scheme_ids:
        row = _merge_scheme_fields(
            scheme_id=scheme_id,
            scheme_name=scheme_names.get(scheme_id, scheme_id),
            official=official_by_scheme.get(scheme_id),
            seed=seed_by_scheme.get(scheme_id),
            allowlist_official_url=allowlist_urls.get(scheme_id),
        )
        if not row.source_url:
            missing_notes.append(f"{scheme_id}: missing official source_url")
        for missing in row.missing_fields:
            missing_notes.append(f"{scheme_id}: missing field {missing}")
            logger.warning("Missing field %s for %s", missing, scheme_id)
        # Never allow groww.in as citation
        if "groww.in" in _host(row.source_url):
            raise ValueError(f"Groww URL must not be used as citation for {scheme_id}: {row.source_url}")
        scheme_rows.append(row)

    process_rows = _build_process_facts(extractions, sources)
    factsheet = _build_factsheet_pointer(extractions, sources)

    payload: dict[str, Any] = {
        "amc": AMC_NAME,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "schema": "Architecture §6.3 scheme rows + process_facts + factsheet_pointer",
        "schemes": [r.to_dict() for r in scheme_rows],
        "process_facts": [r.to_dict() for r in process_rows],
        "factsheet_pointer": factsheet.to_dict() if factsheet else None,
        "notes": [
            "Prefer official_scheme_page fields; seed used only as fill-in.",
            "source_url on scheme rows is always the official citation target.",
            "factsheets_index is not a scheme FAQ row; pointer kept for PERFORMANCE routing.",
            *missing_notes,
        ],
    }

    result = FactsBuildResult(
        scheme_count=len(scheme_rows),
        process_fact_count=len(process_rows),
        missing_field_notes=missing_notes,
        payload=payload,
    )

    if write_output:
        processed_dir.mkdir(parents=True, exist_ok=True)
        out_path = processed_dir / FACTS_NAME
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result.facts_path = _display_path(out_path)
        logger.info(
            "Wrote facts for %d schemes + %d process facts → %s",
            result.scheme_count,
            result.process_fact_count,
            result.facts_path,
        )

    return result


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = build_facts()
    print(
        f"Built facts for {result.scheme_count} schemes, "
        f"{result.process_fact_count} process facts → {result.facts_path}"
    )
    for note in result.missing_field_notes:
        print(f"  NOTE: {note}")
    for scheme in result.payload.get("schemes") or []:
        present = [k for k in SCHEME_CORE_FIELDS if scheme.get(k)]
        print(f"  {scheme['scheme_id']}: {', '.join(present)} | cite={scheme.get('source_url')}")
    return 0 if result.scheme_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
