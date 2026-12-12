"""Phase 1 Task 1 — fetcher unit tests (mocked HTTP, no live network)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from ingestion.fetch import (
    FetchTarget,
    collect_fetch_targets,
    fetch_all,
    fetch_url,
)
from ingestion.sources import load_sources

ROOT = Path(__file__).resolve().parents[1]


def test_collect_fetch_targets_includes_seeds_and_official():
    targets = collect_fetch_targets()
    urls = {t.url for t in targets}
    roles = {t.role for t in targets}

    assert "seed" in roles
    assert "official_scheme_page" in roles
    assert "factsheets_index" in roles
    assert "process_doc" in roles

    # Five Groww seeds
    seed_urls = [t.url for t in targets if t.role == "seed"]
    assert len(seed_urls) == 5
    assert all(u.startswith("https://groww.in/") for u in seed_urls)

    # Shared factsheets index is deduplicated to one fetch
    factsheet_hits = [t for t in targets if "factsheets" in t.url]
    assert len(factsheet_hits) == 1

    # No educational refusal-only URLs in corpus fetch list
    assert "https://investor.sebi.gov.in/" not in urls
    assert "https://www.amfiindia.com/investor-corner/knowledge-center" not in urls

    data = load_sources()
    for scheme in data["schemes"]:
        assert scheme["seed_url"] in urls
        assert scheme["official_urls"]["scheme_page"] in urls


def test_fetch_url_saves_html_and_fetched_at(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"].startswith("Project-M2")
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<html><body>expense ratio 1.2%</body></html>",
        )

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, headers={"User-Agent": "Project-M2-Test/0.1"})
    target = FetchTarget(
        url="https://example.com/scheme",
        role="official_scheme_page",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        scheme_name="HDFC Mid Cap Fund - Direct Growth",
    )

    record = fetch_url(
        client,
        target,
        raw_dir=tmp_path,
        run_timestamp="20261129T120000Z",
        fetched_at="2026-11-29",
    )

    assert record.ok is True
    assert record.fetched_at == "2026-11-29"
    assert record.status_code == 200
    assert record.content_hash
    assert record.byte_length and record.byte_length > 0
    assert record.raw_path is not None
    assert record.meta_path is not None

    saved = list(tmp_path.glob("*.html"))
    assert len(saved) == 1
    raw_file = saved[0]
    meta_file = tmp_path / f"{raw_file.name}.meta.json"

    assert raw_file.read_bytes().startswith(b"<html>")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta["fetched_at"] == "2026-11-29"
    assert meta["url"] == target.url
    assert meta["scheme_id"] == target.scheme_id
    assert "20261129T120000Z" in raw_file.name
    assert Path(record.raw_path).name == raw_file.name


def test_fetch_url_records_http_error(tmp_path: Path):
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="missing"))
    client = httpx.Client(transport=transport)
    target = FetchTarget(url="https://example.com/missing", role="seed", scheme_id="x")

    record = fetch_url(
        client,
        target,
        raw_dir=tmp_path,
        run_timestamp="20261129T120000Z",
        fetched_at="2026-11-29",
    )
    assert record.ok is False
    assert record.status_code == 404
    assert record.error == "HTTP 404"
    assert list(tmp_path.glob("*")) == []


def test_fetch_all_writes_manifest_and_rate_limits(tmp_path: Path, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("ingestion.fetch.time.sleep", lambda s: sleeps.append(s))

    pages = {
        "https://example.com/a": b"<html>a</html>",
        "https://example.com/b": b"<html>b</html>",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = pages[str(request.url)]
        return httpx.Response(200, headers={"content-type": "text/html"}, content=body)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(
        transport=transport,
        headers={"User-Agent": "Project-M2-MutualFundFAQ/0.1 (+test)"},
    )
    targets = [
        FetchTarget(url="https://example.com/a", role="seed", scheme_id="scheme-a"),
        FetchTarget(url="https://example.com/b", role="official_scheme_page", scheme_id="scheme-b"),
    ]

    result = fetch_all(
        raw_dir=tmp_path,
        rate_limit_seconds=1.5,
        user_agent="Project-M2-MutualFundFAQ/0.1 (+test)",
        targets=targets,
        client=client,
        sources_path=ROOT / "ingestion" / "sources.yaml",
    )

    assert result.ok_count == 2
    assert result.fail_count == 0
    assert result.fetched_at_batch  # YYYY-MM-DD
    assert len(result.fetched_at_batch) == 10
    assert sleeps == [1.5]  # one pause between two requests

    manifest = tmp_path / "manifest.json"
    assert manifest.is_file()
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["ok_count"] == 2
    assert payload["targets_planned"] == 2
    assert all(doc["fetched_at"] == result.fetched_at_batch for doc in payload["documents"])
    assert len(list(tmp_path.glob("*.html"))) == 2
    assert len(list(tmp_path.glob("*.meta.json"))) == 2


def test_fetch_pdf_extension(tmp_path: Path):
    pdf_bytes = b"%PDF-1.4 fake"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=pdf_bytes,
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    target = FetchTarget(url="https://example.com/sheet.pdf", role="factsheets_index")
    record = fetch_url(
        client,
        target,
        raw_dir=tmp_path,
        run_timestamp="20261129T120000Z",
        fetched_at="2026-11-29",
    )
    assert record.ok
    saved = list(tmp_path.glob("*.pdf"))
    assert len(saved) == 1
    assert saved[0].read_bytes() == pdf_bytes
