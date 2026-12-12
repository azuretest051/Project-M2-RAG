"""Loader for ``ingestion/sources.yaml`` allowlist."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

DEFAULT_SOURCES_PATH = Path(__file__).resolve().parent / "sources.yaml"

DEFAULT_ALLOWED_DOMAINS = (
    "hdfcfund.com",
    "files.hdfcfund.com",
    "amfiindia.com",
    "sebi.gov.in",
)


def load_sources(path: Path | str | None = None) -> dict[str, Any]:
    """Load and return the source allowlist YAML as a dict."""
    sources_path = Path(path) if path else DEFAULT_SOURCES_PATH
    if not sources_path.is_file():
        raise FileNotFoundError(f"Sources file not found: {sources_path}")
    with sources_path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError("sources.yaml must parse to a mapping")
    return data


def list_scheme_ids(path: Path | str | None = None) -> list[str]:
    """Return scheme_id values from the allowlist."""
    data = load_sources(path)
    schemes = data.get("schemes") or []
    return [s["scheme_id"] for s in schemes if isinstance(s, dict) and "scheme_id" in s]


def allowed_citation_domains(path: Path | str | None = None) -> list[str]:
    """Return allowlisted citation host suffixes from ``sources.yaml``."""
    try:
        data = load_sources(path)
    except FileNotFoundError:
        return list(DEFAULT_ALLOWED_DOMAINS)
    policy = data.get("source_policy") or {}
    domains = policy.get("allowed_domains") or list(DEFAULT_ALLOWED_DOMAINS)
    return [str(d).lower().lstrip(".") for d in domains if d]


def is_allowlisted_citation_url(url: str | None, path: Path | str | None = None) -> bool:
    """True when ``url`` is http(s) and its host ends with an allowlisted domain."""
    if not url:
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    for domain in allowed_citation_domains(path):
        if host == domain or host.endswith("." + domain):
            return True
    return False


def educational_url_for(intent: str, path: Path | str | None = None) -> str:
    """Pick an educational URL for refusal / advisory intents."""
    data = load_sources(path)
    links = data.get("educational_links") or {}
    intent_upper = intent.upper()
    for entry in links.values():
        if not isinstance(entry, dict):
            continue
        use_for = {str(x).upper() for x in (entry.get("use_for") or [])}
        if intent_upper in use_for and entry.get("url"):
            return str(entry["url"])
    default = links.get("refusal_default") or {}
    return str(default.get("url") or "https://www.amfiindia.com/investor-corner/knowledge-center")
