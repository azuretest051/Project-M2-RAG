"""Phase 0 foundation checks: sources, prompts, PII patterns."""

from __future__ import annotations

from pathlib import Path

from backend.pii_patterns import PII_REJECTION_MESSAGE, contains_pii, find_pii_categories
from backend.prompts import load_prompt, render_template
from ingestion.sources import educational_url_for, list_scheme_ids, load_sources

ROOT = Path(__file__).resolve().parents[1]


def test_sources_yaml_has_five_hdfc_schemes():
    data = load_sources()
    assert data["amc"]["id"] == "hdfc"
    scheme_ids = list_scheme_ids()
    assert len(scheme_ids) == 5
    assert "hdfc-large-cap-fund-direct-growth" in scheme_ids
    for scheme in data["schemes"]:
        assert scheme["seed_url"].startswith("https://groww.in/")
        assert "official_urls" in scheme
        assert scheme["official_urls"].get("factsheets_index")


def test_educational_links_present():
    url = educational_url_for("ADVISORY")
    assert url.startswith("https://")
    assert "amfiindia.com" in url or "sebi.gov.in" in url or "investor.sebi.gov.in" in url


def test_prompt_templates_exist_and_load():
    factual = load_prompt("factual_system")
    assert "at most 3 sentences" in factual.lower() or "at most 3 sentences" in factual
    assert "Last updated from sources" in factual

    refusal = render_template(
        "refusal",
        educational_url="https://www.amfiindia.com/investor-corner/knowledge-center",
        source_date="2026-11-28",
    )
    assert "investment advice" in refusal.lower()
    assert "https://www.amfiindia.com/investor-corner/knowledge-center" in refusal
    assert "Last updated from sources: 2026-11-28" in refusal

    performance = render_template(
        "performance",
        factsheet_url="https://www.hdfcfund.com/mutual-funds/factsheets",
        source_date="2026-11-28",
    )
    assert "factsheet" in performance.lower()
    assert "https://www.hdfcfund.com/mutual-funds/factsheets" in performance


def test_pii_patterns_detect_common_identifiers():
    assert "pan" in find_pii_categories("My PAN is ABCDE1234F")
    assert "email" in find_pii_categories("reach me at user@example.com")
    assert "phone" in find_pii_categories("call 9876543210")
    assert contains_pii("OTP is 123456 for verification")
    assert not contains_pii("What is the expense ratio of HDFC Large Cap Fund?")
    assert "personal or account identifiers" in PII_REJECTION_MESSAGE.lower()


def test_phase0_skeleton_paths_exist():
    expected = [
        ROOT / "data" / "raw" / ".gitkeep",
        ROOT / "data" / "processed" / ".gitkeep",
        ROOT / "data" / "vector_store" / ".gitkeep",
        ROOT / "ingestion" / "sources.yaml",
        ROOT / "backend" / "prompts" / "factual_system.txt",
        ROOT / "backend" / "pii_patterns.py",
        ROOT / ".env.example",
        ROOT / ".gitignore",
        ROOT / "requirements.txt",
    ]
    missing = [str(p) for p in expected if not p.exists()]
    assert missing == []
