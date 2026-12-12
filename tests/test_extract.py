"""Phase 1 Task 2 — extractor unit tests (fixture HTML, no network)."""

from __future__ import annotations

import json
from pathlib import Path

from ingestion.extract import (
    extract_all,
    extract_document,
    html_to_clean_text,
)

ROOT = Path(__file__).resolve().parents[1]

HDFC_NEXT_FIXTURE = """<!DOCTYPE html>
<html>
<head>
  <title>Invest in the HDFC Mid Cap Fund Regular Plan Mutual Fund | HDFC Mutual Fund</title>
  <link rel="canonical" href="https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular" />
</head>
<body>
  <nav>Home Products Learn</nav>
  <header>Site Header</header>
  <main>
    <h1>HDFC Mid Cap Fund</h1>
    <p>Expense ratio details appear in structured data.</p>
  </main>
  <footer>Copyright</footer>
  <script id="__NEXT_DATA__" type="application/json">%NEXT%</script>
</body>
</html>
"""

GROWW_NEXT_FIXTURE = """<!DOCTYPE html>
<html>
<head><title>HDFC Mid Cap Fund Direct Growth</title></head>
<body>
  <nav>Groww nav</nav>
  <main><p>Scheme page</p></main>
  <script id="__NEXT_DATA__" type="application/json">%NEXT%</script>
</body>
</html>
"""


def _hdfc_next_json() -> str:
    payload = {
        "props": {
            "pageProps": {
                "singleFundResponse": {
                    "data": {
                        "banner": {"title": "HDFC Mid Cap Fund", "name": "Mid Cap Fund"},
                        "details": [
                            {
                                "Overview": {
                                    "data": {
                                        "terDirecct": 0.73,
                                        "terRegular": 1.30,
                                        "minimumSip": "100",
                                        "exitLoad": (
                                            "<div><p>Exit Load of 1.00% if redeemed within 1 year.</p></div>"
                                        ),
                                        "lockIn": (
                                            "<div><p>A lock-in period is the fixed duration. "
                                            "For example, ELSS Funds have a 3-year lock-in.</p></div>"
                                        ),
                                        "lockInValue": None,
                                        "benchmark": ["NIFTY Midcap 150 Index (Total Returns Index)"],
                                        "risk": [{"name": "Very High"}],
                                    }
                                }
                            }
                        ],
                    }
                }
            }
        }
    }
    return json.dumps(payload)


def _groww_next_json() -> str:
    payload = {
        "props": {
            "pageProps": {
                "mfServerSideData": {
                    "scheme_name": "HDFC Mid Cap Fund Direct Growth",
                    "expense_ratio": "0.73",
                    "exit_load": "Exit load of 1% if redeemed within 1 year.",
                    "min_sip_investment": 100,
                    "lock_in": {"years": None, "months": None, "days": None},
                    "benchmark_name": "NIFTY Midcap 150 Total Return Index",
                    "return_stats": [{"risk": "Very High"}],
                }
            }
        }
    }
    return json.dumps(payload)


def test_html_to_clean_text_strips_nav_and_scripts():
    html = """
    <html><body>
      <nav>Skip me nav</nav>
      <script>var x=1;</script>
      <main><p>Expense ratio 0.73%</p><p>Useful body</p></main>
      <footer>Footer chrome</footer>
    </body></html>
    """
    text = html_to_clean_text(html)
    assert "Expense ratio 0.73%" in text
    assert "Useful body" in text
    assert "Skip me nav" not in text
    assert "var x=1" not in text
    assert "Footer chrome" not in text


def test_extract_hdfc_official_fields():
    html = HDFC_NEXT_FIXTURE.replace("%NEXT%", _hdfc_next_json())
    doc = extract_document(
        html,
        source_url="https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
        fetched_at="2026-11-29",
        role="official_scheme_page",
        raw_path="data/raw/fixture.html",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        preferred_scheme_name="HDFC Mid Cap Fund - Direct Growth",
    )
    assert doc.source_url.endswith("/hdfc-mid-cap-fund/regular")
    assert doc.scheme_name == "HDFC Mid Cap Fund - Direct Growth"
    assert doc.extractor == "hdfc_next"
    assert doc.fields.expense_ratio == "0.73%"
    assert doc.fields.min_sip == "₹100"
    assert "1.00%" in (doc.fields.exit_load or "")
    assert doc.fields.riskometer == "Very High"
    assert "NIFTY Midcap 150" in (doc.fields.benchmark or "")
    assert doc.fields.lock_in == "Not applicable"
    assert "Expense ratio details" in doc.clean_text
    assert "Home Products Learn" not in doc.clean_text


def test_extract_groww_seed_fields():
    html = GROWW_NEXT_FIXTURE.replace("%NEXT%", _groww_next_json())
    doc = extract_document(
        html,
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        fetched_at="2026-11-29",
        role="seed",
        raw_path="data/raw/seed.html",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
    )
    assert doc.extractor == "groww_next"
    assert doc.scheme_name == "HDFC Mid Cap Fund Direct Growth"
    assert doc.fields.expense_ratio == "0.73%"
    assert doc.fields.min_sip == "₹100"
    assert doc.fields.lock_in == "Not applicable"
    assert doc.fields.riskometer == "Very High"
    assert "discovery" in " ".join(doc.notes).lower()


def test_extract_process_doc_notes():
    html = """
    <html><body>
      <h1>Download CAS</h1>
      <p>Investors can get a consolidated account statement (CAS) via e-CAS.</p>
      <p>Use MF Central to download portfolio and CAS for a chosen period.</p>
      <p>CAMS and KFintech provide mail-back services.</p>
    </body></html>
    """
    doc = extract_document(
        html,
        source_url="https://www.amfiindia.com/online-center/download-cas",
        fetched_at="2026-11-29",
        role="process_doc",
        raw_path="data/raw/process.html",
        doc_id="download-statements-capital-gains",
    )
    assert doc.extractor == "process_html"
    assert doc.fields.statements_process
    assert "consolidated account statement" in doc.fields.statements_process.lower()


def test_extract_all_writes_outputs(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    processed_dir = tmp_path / "processed"
    raw_dir.mkdir()
    html = HDFC_NEXT_FIXTURE.replace("%NEXT%", _hdfc_next_json())
    raw_file = raw_dir / "sample_official.html"
    raw_file.write_text(html, encoding="utf-8")

    documents = [
        {
            "ok": True,
            "raw_path": str(raw_file),
            "url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
            "final_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
            "fetched_at": "2026-11-29",
            "role": "official_scheme_page",
            "scheme_id": "hdfc-mid-cap-fund-direct-growth",
            "scheme_name": "HDFC Mid Cap Fund - Direct Growth",
        }
    ]
    result = extract_all(
        raw_dir=raw_dir,
        processed_dir=processed_dir,
        sources_path=ROOT / "ingestion" / "sources.yaml",
        documents=documents,
        write_outputs=True,
    )
    assert result.document_count == 1
    assert result.documents[0].fields.expense_ratio == "0.73%"
    assert (processed_dir / "extractions.jsonl").is_file()
    assert (processed_dir / "cleaned" / "sample_official.txt").is_file()
    line = (processed_dir / "extractions.jsonl").read_text(encoding="utf-8").strip()
    payload = json.loads(line)
    assert payload["fields"]["expense_ratio"] == "0.73%"
    assert payload["clean_text"] == ""
    assert payload["clean_text_preview"]
