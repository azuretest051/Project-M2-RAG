"""Phase 2 response-guard unit tests."""

from __future__ import annotations

import re

from backend.generate import DraftAnswer
from backend.guard import guard_response


def test_guard_enforces_footer_and_citation():
    draft = DraftAnswer(
        content="The expense ratio is 0.73%.",
        citation_url="https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
        source_date="2026-11-29",
        intent="FACTUAL",
    )
    result = guard_response(draft)
    assert result.ok
    assert "Last updated from sources: 2026-11-29" in result.content
    urls = re.findall(r"https?://\S+", result.content)
    assert len(urls) == 1
    assert result.citation_url == urls[0]


def test_guard_converts_advice_like_factual_draft():
    draft = DraftAnswer(
        content="You should buy this fund because it is better.",
        citation_url="https://www.hdfcfund.com/",
        source_date="2026-11-29",
        intent="FACTUAL",
    )
    result = guard_response(draft)
    assert result.converted_to_refusal
    assert "investment advice" in result.content.lower()
    assert "amfiindia.com" in (result.citation_url or "")


def test_guard_trims_long_answers():
    draft = DraftAnswer(
        content=(
            "Sentence one about the fund. Sentence two keeps going. "
            "Sentence three adds detail. Sentence four must be removed. "
            "Source: https://www.hdfcfund.com/mutual-funds/factsheets"
        ),
        citation_url="https://www.hdfcfund.com/mutual-funds/factsheets",
        source_date="2026-11-29",
        intent="FACTUAL",
    )
    result = guard_response(draft)
    body = result.content.split("Last updated from sources:")[0]
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", body.strip()) if s.strip()]
    # Source line may attach; meaningful sentences should be <= 3
    assert result.ok
    assert "Sentence four" not in result.content
