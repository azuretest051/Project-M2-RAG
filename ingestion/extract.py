"""Extract clean text and FAQ fields from fetched corpus pages.

Phase 1 Task 2 — Extractor:
- Clean HTML → text; strip nav/boilerplate
- Extract scheme name and canonical/official ``source_url``
- Pull FAQ fields where present (expense ratio, exit load, min SIP,
  lock-in, riskometer, benchmark, statement/capital-gains process notes)
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag
from dotenv import load_dotenv

from ingestion.sources import DEFAULT_SOURCES_PATH, load_sources

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW_DIR = ROOT / "data" / "raw"
DEFAULT_PROCESSED_DIR = ROOT / "data" / "processed"
MANIFEST_NAME = "manifest.json"
EXTRACTIONS_NAME = "extractions.jsonl"
CLEANED_DIRNAME = "cleaned"

FAQ_FIELDS = (
    "expense_ratio",
    "exit_load",
    "min_sip",
    "lock_in",
    "riskometer",
    "benchmark",
    "statements_process",
)

BOILERPLATE_TAGS = (
    "script",
    "style",
    "noscript",
    "svg",
    "iframe",
    "nav",
    "footer",
    "header",
    "form",
)


@dataclass
class ExtractedFields:
    """FAQ fields extracted from a single document (None = not found)."""

    expense_ratio: str | None = None
    exit_load: str | None = None
    min_sip: str | None = None
    lock_in: str | None = None
    riskometer: str | None = None
    benchmark: str | None = None
    statements_process: str | None = None

    def non_empty(self) -> dict[str, str]:
        return {k: v for k, v in asdict(self).items() if v}


@dataclass
class ExtractedDocument:
    """One cleaned document with optional structured FAQ fields."""

    raw_path: str
    source_url: str
    fetched_at: str
    role: str
    scheme_id: str | None = None
    scheme_name: str | None = None
    doc_id: str | None = None
    title: str | None = None
    clean_text: str = ""
    clean_text_path: str | None = None
    fields: ExtractedFields = field(default_factory=ExtractedFields)
    extractor: str | None = None  # hdfc_next | groww_next | html_text | process_html
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return payload


@dataclass
class ExtractResult:
    """Summary of an extract run."""

    documents: list[ExtractedDocument] = field(default_factory=list)
    extractions_path: str | None = None
    cleaned_dir: str | None = None

    @property
    def document_count(self) -> int:
        return len(self.documents)

    def field_hit_counts(self) -> dict[str, int]:
        counts = {name: 0 for name in FAQ_FIELDS}
        for doc in self.documents:
            for name, value in doc.fields.non_empty().items():
                counts[name] = counts.get(name, 0) + 1
        return counts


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


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _html_fragment_to_text(fragment: str | None) -> str | None:
    if fragment is None:
        return None
    if not isinstance(fragment, str):
        fragment = str(fragment)
    if "<" in fragment and ">" in fragment:
        soup = BeautifulSoup(fragment, "lxml")
        text = _collapse_ws(soup.get_text(" ", strip=True))
    else:
        text = _collapse_ws(fragment)
    return text or None


def _normalize_percent(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Keep two decimals when useful, else compact
        num = float(value)
        text = f"{num:.2f}".rstrip("0").rstrip(".")
        return f"{text}%"
    text = _collapse_ws(str(value))
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return f"{text}%"
    if "%" not in text and re.search(r"\d", text):
        # e.g. "0.73" already handled; leave descriptive strings as-is
        pass
    return text


def _normalize_sip(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        amount = int(value) if float(value).is_integer() else value
        return f"₹{amount}"
    text = _collapse_ws(str(value))
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return f"₹{text}"
    if "₹" not in text and re.fullmatch(r"[\d,]+", text.replace(",", "")):
        return f"₹{text}"
    return text


def _normalize_lock_in(value: Any, *, explicit_missing: bool = False) -> str | None:
    """Return lock-in text; non-ELSS funds become 'Not applicable' when known absent."""
    if isinstance(value, dict):
        years, months, days = value.get("years"), value.get("months"), value.get("days")
        if years is None and months is None and days is None:
            return "Not applicable"
        parts = []
        if years:
            parts.append(f"{years} year{'s' if years != 1 else ''}")
        if months:
            parts.append(f"{months} month{'s' if months != 1 else ''}")
        if days:
            parts.append(f"{days} day{'s' if days != 1 else ''}")
        return ", ".join(parts) if parts else "Not applicable"

    text = _html_fragment_to_text(value) if isinstance(value, str) else None
    if text:
        # Educational boilerplate without a numeric period → N/A for non-ELSS
        if re.search(r"\b\d+\s*-?\s*year", text, re.I) and "ELSS" in text and "example" in text.lower():
            return "Not applicable"
        if re.search(r"\b\d+\s*(year|month|day)", text, re.I):
            return text
        if "not applicable" in text.lower() or text.upper() == "N/A":
            return "Not applicable"
        # Pure definition text without a scheme-specific value
        if "lock-in period is the fixed duration" in text.lower():
            return "Not applicable"
        return text

    if explicit_missing:
        return "Not applicable"
    return None


def html_to_clean_text(html: str, *, strip_chrome: bool = True) -> str:
    """Strip scripts/nav/boilerplate and return readable page text."""
    soup = BeautifulSoup(html, "lxml")
    for tag in list(soup(list(BOILERPLATE_TAGS))):
        tag.decompose()

    if strip_chrome:
        # Drop common chrome by role/class/id heuristics (collect first — safe under mutate)
        chrome_nodes: list[Tag] = []
        for node in soup.find_all(True):
            if not isinstance(node, Tag) or not getattr(node, "attrs", None):
                continue
            role = (node.get("role") or "").lower()
            classes = " ".join(node.get("class") or []).lower()
            node_id = (node.get("id") or "").lower()
            blob = f"{role} {classes} {node_id}"
            if any(
                token in blob
                for token in (
                    "navigation",
                    "navbar",
                    "cookie",
                    "newsletter",
                    "breadcrumb",
                    "social-share",
                    "footer-links",
                )
            ):
                chrome_nodes.append(node)
        for node in chrome_nodes:
            node.decompose()

    text = soup.get_text("\n", strip=True)
    # Collapse excessive blank lines while keeping paragraph breaks
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def _parse_next_data(html: str) -> dict[str, Any] | None:
    soup = BeautifulSoup(html, "lxml")
    tag = soup.find("script", id="__NEXT_DATA__")
    if not tag or not tag.string:
        return None
    try:
        data = json.loads(tag.string)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _canonical_url(html: str, fallback: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    link = soup.find("link", rel=lambda v: v and "canonical" in v)
    if link and link.get("href"):
        return str(link["href"]).strip()
    og = soup.find("meta", property="og:url")
    if og and og.get("content"):
        return str(og["content"]).strip()
    return fallback


def _page_title(html: str) -> str | None:
    soup = BeautifulSoup(html, "lxml")
    if soup.title and soup.title.string:
        return _collapse_ws(soup.title.string)
    return None


def _hdfc_overview(next_data: dict[str, Any]) -> dict[str, Any] | None:
    try:
        details = next_data["props"]["pageProps"]["singleFundResponse"]["data"]["details"]
    except (KeyError, TypeError):
        return None
    if not isinstance(details, list):
        return None
    for block in details:
        if isinstance(block, dict) and "Overview" in block:
            data = block["Overview"].get("data")
            return data if isinstance(data, dict) else None
    return None


def _hdfc_banner_title(next_data: dict[str, Any]) -> str | None:
    try:
        banner = next_data["props"]["pageProps"]["singleFundResponse"]["data"]["banner"]
    except (KeyError, TypeError):
        return None
    if isinstance(banner, dict):
        title = banner.get("title") or banner.get("name")
        return _collapse_ws(str(title)) if title else None
    return None


def extract_hdfc_official_fields(next_data: dict[str, Any]) -> ExtractedFields:
    """Pull FAQ fields from HDFC AMC scheme ``__NEXT_DATA__`` Overview."""
    overview = _hdfc_overview(next_data)
    fields = ExtractedFields()
    if not overview:
        return fields

    # API typo: terDirecct = Direct-plan TER
    ter_direct = overview.get("terDirecct")
    if ter_direct is None:
        ter_direct = overview.get("terDirect")
    fields.expense_ratio = _normalize_percent(ter_direct)

    fields.exit_load = _html_fragment_to_text(overview.get("exitLoad"))
    if not fields.exit_load and overview.get("exitLoadValue") is not None:
        fields.exit_load = _html_fragment_to_text(str(overview.get("exitLoadValue")))

    fields.min_sip = _normalize_sip(overview.get("minimumSip"))

    if overview.get("lockInValue") is not None:
        fields.lock_in = _normalize_lock_in(overview.get("lockInValue"))
    else:
        fields.lock_in = _normalize_lock_in(overview.get("lockIn"), explicit_missing=True)

    risk = overview.get("risk")
    if isinstance(risk, list) and risk:
        first = risk[0]
        if isinstance(first, dict) and first.get("name"):
            fields.riskometer = _collapse_ws(str(first["name"]))
    elif isinstance(risk, str):
        fields.riskometer = _collapse_ws(risk)

    benchmark = overview.get("benchmark")
    if isinstance(benchmark, list) and benchmark:
        fields.benchmark = _collapse_ws(", ".join(str(x) for x in benchmark if x))
    elif isinstance(benchmark, str):
        fields.benchmark = _collapse_ws(benchmark)

    return fields


def extract_groww_seed_fields(next_data: dict[str, Any]) -> tuple[ExtractedFields, str | None]:
    """Pull FAQ fields from Groww seed ``__NEXT_DATA__`` (discovery only)."""
    fields = ExtractedFields()
    try:
        mf = next_data["props"]["pageProps"]["mfServerSideData"]
    except (KeyError, TypeError):
        return fields, None
    if not isinstance(mf, dict):
        return fields, None

    scheme_name = mf.get("scheme_name")
    fields.expense_ratio = _normalize_percent(mf.get("expense_ratio"))
    fields.exit_load = _html_fragment_to_text(mf.get("exit_load"))
    fields.min_sip = _normalize_sip(mf.get("min_sip_investment"))
    fields.lock_in = _normalize_lock_in(mf.get("lock_in"), explicit_missing=True)
    fields.benchmark = _collapse_ws(
        str(mf.get("benchmark_name") or mf.get("benchmark") or "")
    ) or None

    risk = None
    stats = mf.get("return_stats")
    if isinstance(stats, list) and stats and isinstance(stats[0], dict):
        risk = stats[0].get("risk")
    if not risk:
        risk = mf.get("nfo_risk")
    fields.riskometer = _collapse_ws(str(risk)) if risk else None

    return fields, _collapse_ws(str(scheme_name)) if scheme_name else None


def extract_process_notes(clean_text: str, source_url: str) -> str | None:
    """Summarize statement / capital-gains download guidance from help pages."""
    if not clean_text:
        return None
    host = urlparse(source_url).netloc.lower()
    text = _collapse_ws(clean_text)

    if "amfiindia.com" in host or "download cas" in text.lower() or "consolidated account statement" in text.lower():
        # Keep a concise factual note (not the whole page)
        sentences = re.split(r"(?<=[.!?])\s+", text)
        keep: list[str] = []
        for sent in sentences:
            low = sent.lower()
            if any(
                token in low
                for token in (
                    "consolidated account statement",
                    "e-cas",
                    "mfcentral",
                    "mf central",
                    "cams",
                    "kfin",
                    "capital gain",
                    "account statement",
                    "download",
                )
            ):
                keep.append(sent)
            if len(keep) >= 4:
                break
        note = " ".join(keep) if keep else text[:800]
        return note[:1200]

    if "hdfcfund.com" in host:
        low = text.lower()
        if any(
            token in low
            for token in (
                "download statement",
                "download a/c statement",
                "a/c statement",
                "e-services",
                "e services",
                "capital gain",
            )
        ):
            # Homepage / services chrome — record that statements are via AMC e-services
            return (
                "HDFC Mutual Fund provides investor e-services including account statement "
                "download from its official website services section. For a consolidated "
                "account statement (CAS) across mutual funds, use AMFI/MF Central guidance."
            )[:1200]
    return None


def extract_document(
    html: str,
    *,
    source_url: str,
    fetched_at: str,
    role: str,
    raw_path: str,
    scheme_id: str | None = None,
    scheme_name: str | None = None,
    doc_id: str | None = None,
    preferred_scheme_name: str | None = None,
) -> ExtractedDocument:
    """Extract clean text + FAQ fields from one HTML document."""
    clean_text = html_to_clean_text(html)
    title = _page_title(html)
    canonical = _canonical_url(html, source_url)
    next_data = _parse_next_data(html)

    doc = ExtractedDocument(
        raw_path=raw_path,
        source_url=canonical,
        fetched_at=fetched_at,
        role=role,
        scheme_id=scheme_id,
        scheme_name=preferred_scheme_name or scheme_name,
        doc_id=doc_id,
        title=title,
        clean_text=clean_text,
    )

    if role == "official_scheme_page" and next_data and _hdfc_overview(next_data):
        doc.fields = extract_hdfc_official_fields(next_data)
        banner = _hdfc_banner_title(next_data)
        if banner and not doc.scheme_name:
            doc.scheme_name = banner
        doc.extractor = "hdfc_next"
    elif role == "seed" and next_data:
        fields, groww_name = extract_groww_seed_fields(next_data)
        doc.fields = fields
        if groww_name:
            doc.scheme_name = doc.scheme_name or groww_name
        doc.extractor = "groww_next"
        doc.notes.append(
            "Groww seed used for field discovery only; cite mapped official source_url in answers."
        )
    elif role == "process_doc":
        # Keep service-link chrome for AMC homepages (statement download often lives in nav)
        process_text = clean_text or html_to_clean_text(html, strip_chrome=False)
        doc.fields.statements_process = extract_process_notes(process_text, canonical)
        doc.extractor = "process_html"
    else:
        doc.extractor = "html_text"
        # Light regex fallbacks on cleaned text for odd pages
        patterns = {
            "expense_ratio": r"(?:expense ratio|TER)\s*[:\-]?\s*(₹?\s*\d+(?:\.\d+)?\s*%?)",
            "min_sip": r"(?:min(?:imum)?\s*SIP)\s*[:\-]?\s*(₹?\s*[\d,]+)",
            "riskometer": r"(?:riskometer)\s*[:\-]?\s*([A-Za-z ][A-Za-z ]{2,40})",
        }
        for field_name, pat in patterns.items():
            m = re.search(pat, clean_text, re.I)
            if m:
                setattr(doc.fields, field_name, _collapse_ws(m.group(1)))

    return doc


def load_manifest(raw_dir: Path | str | None = None) -> dict[str, Any]:
    _load_env()
    if raw_dir is None:
        raw = os.getenv("RAW_DATA_PATH", "data/raw")
        raw_dir = _resolve_under_root(raw)
    else:
        raw_dir = _resolve_under_root(raw_dir)
    path = Path(raw_dir) / MANIFEST_NAME
    if not path.is_file():
        raise FileNotFoundError(f"Fetch manifest not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("manifest.json must be a JSON object")
    return data


def _scheme_name_lookup(sources: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for scheme in sources.get("schemes") or []:
        if isinstance(scheme, dict) and scheme.get("scheme_id") and scheme.get("scheme_name"):
            out[str(scheme["scheme_id"])] = str(scheme["scheme_name"])
    return out


def _official_url_lookup(sources: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for scheme in sources.get("schemes") or []:
        if not isinstance(scheme, dict):
            continue
        sid = scheme.get("scheme_id")
        official = (scheme.get("official_urls") or {}).get("scheme_page")
        if sid and official:
            out[str(sid)] = str(official)
    return out


def extract_all(
    *,
    raw_dir: Path | str | None = None,
    processed_dir: Path | str | None = None,
    sources_path: Path | str | None = None,
    manifest: dict[str, Any] | None = None,
    write_outputs: bool = True,
    documents: Iterable[dict[str, Any]] | None = None,
) -> ExtractResult:
    """Extract all successful fetch records from the manifest."""
    _load_env()
    if raw_dir is None:
        raw_dir = _resolve_under_root(os.getenv("RAW_DATA_PATH", "data/raw"))
    else:
        raw_dir = _resolve_under_root(raw_dir)

    if processed_dir is None:
        processed_dir = _resolve_under_root(os.getenv("PROCESSED_DATA_PATH", "data/processed"))
    else:
        processed_dir = _resolve_under_root(processed_dir)

    sources = load_sources(sources_path or DEFAULT_SOURCES_PATH)
    names = _scheme_name_lookup(sources)
    official_urls = _official_url_lookup(sources)

    if documents is None:
        man = manifest if manifest is not None else load_manifest(raw_dir)
        docs_meta = [d for d in (man.get("documents") or []) if d.get("ok") and d.get("raw_path")]
    else:
        docs_meta = list(documents)

    cleaned_dir = processed_dir / CLEANED_DIRNAME
    if write_outputs:
        cleaned_dir.mkdir(parents=True, exist_ok=True)
        processed_dir.mkdir(parents=True, exist_ok=True)

    result = ExtractResult(cleaned_dir=_display_path(cleaned_dir) if write_outputs else None)

    for meta in docs_meta:
        raw_rel = meta["raw_path"]
        raw_path = _resolve_under_root(raw_rel)
        if not raw_path.is_file():
            logger.warning("Skipping missing raw file: %s", raw_path)
            continue
        # Only HTML extractors for Task 2; PDFs deferred
        if raw_path.suffix.lower() == ".pdf":
            logger.info("Skipping PDF (no text extractor yet): %s", raw_path)
            continue

        html = raw_path.read_text(encoding="utf-8", errors="ignore")
        scheme_id = meta.get("scheme_id")
        preferred_name = names.get(str(scheme_id)) if scheme_id else None
        doc = extract_document(
            html,
            source_url=str(meta.get("final_url") or meta.get("url")),
            fetched_at=str(meta.get("fetched_at") or ""),
            role=str(meta.get("role") or "other"),
            raw_path=_display_path(raw_path),
            scheme_id=str(scheme_id) if scheme_id else None,
            scheme_name=meta.get("scheme_name"),
            doc_id=meta.get("doc_id"),
            preferred_scheme_name=preferred_name,
        )

        # For seed pages, keep discovery fields but prefer mapped official URL as citation target
        if doc.role == "seed" and doc.scheme_id and doc.scheme_id in official_urls:
            doc.notes.append(f"Mapped official citation URL: {official_urls[doc.scheme_id]}")
            # Do not overwrite source_url of the seed page itself; Task 3 merges with official rows.
            # Store mapped URL in notes for clarity.

        if write_outputs:
            stem = raw_path.stem
            clean_path = cleaned_dir / f"{stem}.txt"
            clean_path.write_text(doc.clean_text + ("\n" if doc.clean_text else ""), encoding="utf-8")
            doc.clean_text_path = _display_path(clean_path)
            # Keep JSONL lean: omit full clean_text body (stored on disk)
            # but retain a short preview for debugging.
        result.documents.append(doc)
        logger.info(
            "Extracted %s role=%s fields=%s",
            doc.raw_path,
            doc.role,
            sorted(doc.fields.non_empty().keys()),
        )

    if write_outputs:
        out_path = processed_dir / EXTRACTIONS_NAME
        with out_path.open("w", encoding="utf-8") as fh:
            for doc in result.documents:
                payload = doc.to_dict()
                # Avoid duplicating large cleaned bodies in JSONL
                text = payload.get("clean_text") or ""
                payload["clean_text_preview"] = text[:500]
                payload["clean_text"] = ""
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        result.extractions_path = _display_path(out_path)
        logger.info(
            "Wrote %d extractions to %s",
            result.document_count,
            result.extractions_path,
        )

    return result


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = extract_all()
    hits = result.field_hit_counts()
    print(
        f"Extracted {result.document_count} documents "
        f"→ {result.extractions_path} (cleaned={result.cleaned_dir})"
    )
    print("Field hit counts:", ", ".join(f"{k}={v}" for k, v in hits.items()))
    for doc in result.documents:
        fields = doc.fields.non_empty()
        label = doc.scheme_id or doc.doc_id or doc.role
        print(f"  [{doc.role}] {label}: {', '.join(fields) if fields else '(no FAQ fields)'}")
        for key, value in fields.items():
            print(f"      {key}: {value[:110]}{'…' if len(value) > 110 else ''}")
    return 0 if result.document_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
