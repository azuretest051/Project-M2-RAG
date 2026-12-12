"""Fetch seed and official pages into ``data/raw/`` with provenance metadata.

Phase 1 Task 1 — Fetcher:
- Fetch Groww seed pages and mapped official AMC / process URLs
- Respectful rate limiting + clear User-Agent
- Save raw HTML/PDF under ``data/raw/`` with timestamped filenames
- Record ``fetched_at`` per document (manifest + sidecar metadata)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from ingestion.sources import DEFAULT_SOURCES_PATH, load_sources

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW_DIR = ROOT / "data" / "raw"
DEFAULT_USER_AGENT = "Project-M2-MutualFundFAQ/0.1 (+local-research; facts-only)"
DEFAULT_RATE_LIMIT_SECONDS = 1.0
DEFAULT_TIMEOUT_SECONDS = 30.0
MANIFEST_NAME = "manifest.json"


@dataclass(frozen=True)
class FetchTarget:
    """A single URL to download, with optional scheme / role labels."""

    url: str
    role: str  # seed | official_scheme_page | factsheets_index | process_doc | other
    scheme_id: str | None = None
    scheme_name: str | None = None
    doc_id: str | None = None
    label: str | None = None


@dataclass
class FetchRecord:
    """Provenance for one saved (or failed) fetch."""

    url: str
    fetched_at: str
    role: str
    scheme_id: str | None = None
    scheme_name: str | None = None
    doc_id: str | None = None
    label: str | None = None
    status_code: int | None = None
    content_type: str | None = None
    content_hash: str | None = None
    byte_length: int | None = None
    raw_path: str | None = None
    meta_path: str | None = None
    ok: bool = False
    error: str | None = None
    final_url: str | None = None
    # Phase 4: True when body matched a prior snapshot (no duplicate raw file written)
    reused: bool = False


def _identity_key(url: str, role: str, scheme_id: str | None, doc_id: str | None) -> str:
    return "|".join(
        [
            (url or "").strip(),
            (role or "").strip(),
            (scheme_id or "").strip(),
            (doc_id or "").strip(),
        ]
    )


def _load_prior_by_identity(raw_dir: Path) -> dict[str, dict[str, Any]]:
    """Index the latest prior manifest documents by URL/role/scheme/doc identity."""
    path = raw_dir / MANIFEST_NAME
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    index: dict[str, dict[str, Any]] = {}
    for doc in payload.get("documents") or []:
        if not isinstance(doc, dict) or not doc.get("ok"):
            continue
        key = _identity_key(
            str(doc.get("url") or ""),
            str(doc.get("role") or ""),
            str(doc.get("scheme_id") or "") or None,
            str(doc.get("doc_id") or "") or None,
        )
        index[key] = doc
    return index


@dataclass
class FetchResult:
    """Summary of a fetch run."""

    run_id: str
    fetched_at_batch: str
    raw_dir: str
    targets_planned: int
    records: list[FetchRecord] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.records if r.ok)

    @property
    def fail_count(self) -> int:
        return sum(1 for r in self.records if not r.ok)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp_slug(when: datetime | None = None) -> str:
    dt = when or _utc_now()
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _iso_date(when: datetime | None = None) -> str:
    """Date used in response footers (YYYY-MM-DD)."""
    dt = when or _utc_now()
    return dt.date().isoformat()


def _iso_datetime(when: datetime | None = None) -> str:
    dt = when or _utc_now()
    return dt.isoformat().replace("+00:00", "Z")


def _slugify(value: str, max_len: int = 80) -> str:
    text = value.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = text.strip("-") or "doc"
    return text[:max_len]


def _display_path(path: Path) -> str:
    """Prefer project-relative paths; fall back to absolute for temp dirs."""
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def _extension_for(url: str, content_type: str | None, content: bytes) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".pdf") or (content_type and "pdf" in content_type.lower()):
        return "pdf"
    if content[:4] == b"%PDF":
        return "pdf"
    if content_type:
        ct = content_type.lower()
        if "html" in ct or "xml" in ct:
            return "html"
        if "json" in ct:
            return "json"
        if "text/plain" in ct:
            return "txt"
    # Default: treat as HTML for scheme/seed pages
    return "html"


def _filename_for(
    target: FetchTarget,
    *,
    timestamp: str,
    extension: str,
    content_hash: str,
) -> str:
    parts = [timestamp]
    if target.scheme_id:
        parts.append(_slugify(target.scheme_id))
    elif target.doc_id:
        parts.append(_slugify(target.doc_id))
    else:
        host = urlparse(target.url).netloc or "page"
        parts.append(_slugify(host))
    parts.append(_slugify(target.role))
    parts.append(content_hash[:8])
    return "_".join(parts) + f".{extension}"


def collect_fetch_targets(sources: dict[str, Any] | None = None) -> list[FetchTarget]:
    """Build deduplicated fetch list from ``sources.yaml``.

    Includes Groww seed URLs and mapped official / process pages.
    Educational refusal links are intentionally excluded (not corpus).
    """
    data = sources if sources is not None else load_sources()
    seen: set[str] = set()
    targets: list[FetchTarget] = []

    def add(target: FetchTarget) -> None:
        url = (target.url or "").strip()
        if not url or url in seen:
            return
        seen.add(url)
        targets.append(
            FetchTarget(
                url=url,
                role=target.role,
                scheme_id=target.scheme_id,
                scheme_name=target.scheme_name,
                doc_id=target.doc_id,
                label=target.label,
            )
        )

    for scheme in data.get("schemes") or []:
        if not isinstance(scheme, dict):
            continue
        scheme_id = scheme.get("scheme_id")
        scheme_name = scheme.get("scheme_name")
        seed = scheme.get("seed_url")
        if seed:
            add(
                FetchTarget(
                    url=str(seed),
                    role="seed",
                    scheme_id=str(scheme_id) if scheme_id else None,
                    scheme_name=str(scheme_name) if scheme_name else None,
                    label="groww_seed",
                )
            )
        official = scheme.get("official_urls") or {}
        if isinstance(official, dict):
            if official.get("scheme_page"):
                add(
                    FetchTarget(
                        url=str(official["scheme_page"]),
                        role="official_scheme_page",
                        scheme_id=str(scheme_id) if scheme_id else None,
                        scheme_name=str(scheme_name) if scheme_name else None,
                        label="official_scheme_page",
                    )
                )
            # Shared across schemes — do not bind to one scheme_id
            if official.get("factsheets_index"):
                add(
                    FetchTarget(
                        url=str(official["factsheets_index"]),
                        role="factsheets_index",
                        label="factsheets_index",
                    )
                )

    for doc in data.get("process_docs") or []:
        if not isinstance(doc, dict):
            continue
        doc_id = doc.get("doc_id")
        title = doc.get("title")
        for url in doc.get("urls") or []:
            add(
                FetchTarget(
                    url=str(url),
                    role="process_doc",
                    doc_id=str(doc_id) if doc_id else None,
                    label=str(title) if title else "process_doc",
                )
            )

    return targets


def _load_env() -> None:
    env_path = ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    else:
        load_dotenv(ROOT / ".env.example")


def _settings_from_env() -> dict[str, Any]:
    _load_env()
    raw = os.getenv("RAW_DATA_PATH", "data/raw")
    raw_dir = Path(raw)
    if not raw_dir.is_absolute():
        raw_dir = ROOT / raw_dir
    rate = float(os.getenv("FETCH_RATE_LIMIT_SECONDS", str(DEFAULT_RATE_LIMIT_SECONDS)))
    ua = os.getenv("FETCH_USER_AGENT", DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT
    return {
        "raw_dir": raw_dir,
        "rate_limit_seconds": max(0.0, rate),
        "user_agent": ua,
        "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    }


def _write_sidecar_meta(meta_path: Path, record: FetchRecord) -> None:
    meta_path.write_text(
        json.dumps(asdict(record), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _write_manifest(raw_dir: Path, result: FetchResult) -> Path:
    path = raw_dir / MANIFEST_NAME
    payload = {
        "run_id": result.run_id,
        "fetched_at_batch": result.fetched_at_batch,
        "raw_dir": result.raw_dir,
        "targets_planned": result.targets_planned,
        "ok_count": result.ok_count,
        "fail_count": result.fail_count,
        "documents": [asdict(r) for r in result.records],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def fetch_url(
    client: httpx.Client,
    target: FetchTarget,
    *,
    raw_dir: Path,
    run_timestamp: str,
    fetched_at: str,
    prior_by_identity: dict[str, dict[str, Any]] | None = None,
) -> FetchRecord:
    """Fetch one URL and persist body + sidecar metadata on success.

    When the SHA-256 body matches a prior snapshot for the same identity
    (url + role + scheme_id/doc_id), reuse that raw file instead of writing a
    duplicate timestamped copy. ``fetched_at`` still advances so footers refresh.
    """
    record = FetchRecord(
        url=target.url,
        fetched_at=fetched_at,
        role=target.role,
        scheme_id=target.scheme_id,
        scheme_name=target.scheme_name,
        doc_id=target.doc_id,
        label=target.label,
    )
    try:
        response = client.get(target.url, follow_redirects=True)
        record.status_code = response.status_code
        record.final_url = str(response.url)
        record.content_type = response.headers.get("content-type")
        if response.status_code >= 400:
            record.error = f"HTTP {response.status_code}"
            logger.warning("Fetch failed %s -> %s", target.url, record.error)
            return record

        content = response.content
        digest = hashlib.sha256(content).hexdigest()
        record.content_hash = digest
        record.byte_length = len(content)

        identity = _identity_key(target.url, target.role, target.scheme_id, target.doc_id)
        prior = (prior_by_identity or {}).get(identity) or {}
        prior_hash = prior.get("content_hash")
        prior_raw = prior.get("raw_path")
        if prior_hash == digest and prior_raw:
            prior_path = Path(prior_raw)
            if not prior_path.is_absolute():
                prior_path = ROOT / prior_path
            if prior_path.is_file():
                meta_path = prior_path.with_name(prior_path.name + ".meta.json")
                record.raw_path = _display_path(prior_path)
                record.meta_path = _display_path(meta_path)
                record.ok = True
                record.reused = True
                _write_sidecar_meta(meta_path, record)
                logger.info(
                    "Reused unchanged %s (hash=%s…) from %s; fetched_at=%s",
                    record.raw_path,
                    digest[:8],
                    target.url,
                    fetched_at,
                )
                return record

        extension = _extension_for(str(response.url), record.content_type, content)
        filename = _filename_for(
            target,
            timestamp=run_timestamp,
            extension=extension,
            content_hash=digest,
        )
        raw_path = raw_dir / filename
        meta_path = raw_dir / f"{filename}.meta.json"
        raw_path.write_bytes(content)

        record.raw_path = _display_path(raw_path)
        record.meta_path = _display_path(meta_path)
        record.ok = True
        _write_sidecar_meta(meta_path, record)
        logger.info(
            "Saved %s (%d bytes) from %s",
            record.raw_path,
            record.byte_length,
            target.url,
        )
        return record
    except httpx.HTTPError as exc:
        record.error = f"{type(exc).__name__}: {exc}"
        logger.warning("Fetch error %s -> %s", target.url, record.error)
        return record
    except OSError as exc:
        record.error = f"{type(exc).__name__}: {exc}"
        logger.warning("Write error %s -> %s", target.url, record.error)
        return record


def fetch_all(
    *,
    sources_path: Path | str | None = None,
    raw_dir: Path | str | None = None,
    rate_limit_seconds: float | None = None,
    user_agent: str | None = None,
    timeout_seconds: float | None = None,
    targets: Iterable[FetchTarget] | None = None,
    client: httpx.Client | None = None,
) -> FetchResult:
    """Fetch all configured targets; return records and write ``manifest.json``."""
    settings = _settings_from_env()
    resolved_raw = Path(raw_dir) if raw_dir else settings["raw_dir"]
    if not resolved_raw.is_absolute():
        resolved_raw = ROOT / resolved_raw
    resolved_raw.mkdir(parents=True, exist_ok=True)

    rate = (
        settings["rate_limit_seconds"]
        if rate_limit_seconds is None
        else max(0.0, float(rate_limit_seconds))
    )
    ua = (user_agent or settings["user_agent"]).strip() or DEFAULT_USER_AGENT
    timeout = timeout_seconds if timeout_seconds is not None else settings["timeout_seconds"]

    sources = load_sources(sources_path or DEFAULT_SOURCES_PATH)
    planned = list(targets) if targets is not None else collect_fetch_targets(sources)

    now = _utc_now()
    run_id = _timestamp_slug(now)
    fetched_at = _iso_date(now)
    result = FetchResult(
        run_id=run_id,
        fetched_at_batch=fetched_at,
        raw_dir=_display_path(resolved_raw),
        targets_planned=len(planned),
    )

    owns_client = client is None
    http_client = client or httpx.Client(
        headers={"User-Agent": ua, "Accept": "text/html,application/xhtml+xml,application/pdf,*/*"},
        timeout=timeout,
        follow_redirects=True,
    )
    prior_by_identity = _load_prior_by_identity(resolved_raw)

    try:
        for index, target in enumerate(planned):
            if index > 0 and rate > 0:
                time.sleep(rate)
            record = fetch_url(
                http_client,
                target,
                raw_dir=resolved_raw,
                run_timestamp=run_id,
                fetched_at=fetched_at,
                prior_by_identity=prior_by_identity,
            )
            result.records.append(record)
    finally:
        if owns_client:
            http_client.close()

    manifest_path = _write_manifest(resolved_raw, result)
    logger.info(
        "Fetch complete: %d ok, %d failed, manifest=%s",
        result.ok_count,
        result.fail_count,
        manifest_path,
    )
    return result


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = fetch_all()
    print(
        f"Fetched {result.ok_count}/{result.targets_planned} pages "
        f"(failed={result.fail_count}) into {result.raw_dir}; "
        f"batch fetched_at={result.fetched_at_batch}"
    )
    for record in result.records:
        status = "OK" if record.ok else "FAIL"
        print(f"  [{status}] {record.role}: {record.url}")
        if record.error:
            print(f"         error={record.error}")
        elif record.raw_path:
            print(f"         -> {record.raw_path} (fetched_at={record.fetched_at})")
    return 0 if result.fail_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
